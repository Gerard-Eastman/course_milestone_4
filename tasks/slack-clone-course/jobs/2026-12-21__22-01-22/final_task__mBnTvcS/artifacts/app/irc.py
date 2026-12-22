import asyncio, os, re, sys, json
from core import db, tx, now, token_user, role_of, user_obj, emit

CONNS=[]
PARENT=os.getppid()
IRC_EVENTS=asyncio.Event()
SENT={}


def irc_post(cid,uid,body):
    c=db()
    try:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch or ch['is_archived'] or not __import__('core').can_access(c,uid,ch): return None
        with tx(c):
            cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(cid,uid,body,None,now()))
            mid=cur.lastrowid
            for x in __import__('core').resolve_mentions(c,body,uid,cid):
                c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,x))
            m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
            obj=__import__('core').message_obj(c,m)
            eid,_=emit(c,cid,'message.created',{'message':obj})
            c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
        return mid
    finally:
        c.close()

async def deliver(row):
    frame=json.loads(row['payload'])
    if frame.get('type')!='message.created': return
    msg=frame.get('message') or {}
    mid=msg.get('id')
    sender,pref=SENT.pop(mid,(None,None))
    c=db()
    ch=c.execute('SELECT ch.name,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ch.id=?',(row['channel_id'],)).fetchone()
    author=c.execute('SELECT username FROM users WHERE id=?',(msg.get('author_id'),)).fetchone()
    c.close()
    if not ch: return
    name='#'+ch['slug']+'/'+ch['name']
    if not pref: pref=(author['username']+'!'+author['username']+'@huddle') if author else 'huddle!huddle@huddle'
    for target in list(CONNS):
        if not target['registered'] or target is sender or row['channel_id'] not in target['joined']: continue
        for line in str(msg.get('body','')).split('\n'):
            line=line.replace('\r','')
            if line:
                try: await send(target,':'+pref+' PRIVMSG '+name+' :'+line)
                except Exception: pass

async def irc_tail():
    c=db()
    pos=c.execute('SELECT COALESCE(MAX(seq),0) x FROM events').fetchone()['x']
    c.close()
    while True:
        try:
            try: await asyncio.wait_for(IRC_EVENTS.wait(),.1)
            except asyncio.TimeoutError: pass
            IRC_EVENTS.clear()
            c=db()
            rows=c.execute('SELECT seq,channel_id,event_id,kind,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            c.close()
            for row in rows:
                pos=row['seq']
                await deliver(row)
        except Exception:
            await asyncio.sleep(.1)

def parse_line(line):
    line=line.rstrip('\r\n')
    if not line: return '',[]
    if line.startswith(':'):
        line=line.split(' ',1)[1] if ' ' in line else ''
    if ' :' in line:
        a,b=line.split(' :',1); parts=a.split(); parts.append(b)
    else: parts=line.split()
    return (parts[0].upper(),parts[1:]) if parts else ('',[])

async def send(c,line):
    c['writer'].write((line+'\r\n').encode()); await c['writer'].drain()

def numeric(c,code,rest):
    return f":huddle {code} {c['nick'] or '*'} {rest}"

def prefix(c):
    return f":{c['nick']}!{c['user']}@huddle"

def channel_for(c,name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,chname=name[1:].split('/',1)
    x=c.execute('SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=? AND ch.is_dm=0',(slug,chname)).fetchone()
    return x

async def register(c):
    if c['registered'] or not c['user'] or not c['nick']: return
    if not c['dbuser']: return
    c['registered']=True; n=c['nick']; u=c['user']
    for line in [f"001 {n} :Welcome to the Huddle IRC gateway {n}!{u}@huddle",f"002 {n} :Your host is huddle",f"003 {n} :This server was created today",f"004 {n} huddle huddle-1.0 o nt",f"005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server",f"422 {n} :MOTD File is missing"]:
        await send(c,':huddle '+line)

async def names(c,ch,name):
    vals=[]
    for x in list(CONNS):
        if ch['id'] in x['joined'] and x['registered']: vals.append(x['nick'])
    await send(c,numeric(c,'353',f'= {name} :{" ".join(vals)}'))
    await send(c,numeric(c,'366',f'{name} :End of /NAMES list'))

async def join(c,namestr):
    for name in namestr.split(','):
        ch=channel_for(c['db'],name)
        if not ch:
            await send(c,numeric(c,'403',f'{name} :No such channel')); continue
        uid=c['dbuser']['id']; member=c['db'].execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
        w=c['db'].execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        role=role_of(c['db'],uid,ch['workspace_id'])
        allowed=bool(member)
        if not allowed and not ch['is_private'] and not ch['is_archived'] and role!='guest' and (role or w['join_mode']=='open'):
            with tx(c['db']):
                if not role:
                    c['db'].execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(ch['workspace_id'],uid,'member',now()))
                cur=c['db'].execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,now()))
                if cur.rowcount:
                    u=c['dbuser']; emit(c['db'],ch['id'],'member.joined',{'user_id':uid,'user':user_obj(u)})
            allowed=True
        if not allowed:
            await send(c,numeric(c,'403',f'{name} :No such channel')); continue
        c['joined'][ch['id']]=name
        await send(c,f"{prefix(c)} JOIN {name}")
        await names(c,ch,name)

async def dispatch(c,cmd,args):
    if cmd=='PASS':
        if c['registered']: await send(c,numeric(c,'462',':You may not reregister')); return
        if not args: await send(c,':huddle 461 * PASS :Not enough parameters'); return
        u=token_user(c['db'],args[0])
        if not u: await send(c,':huddle 464 * :Password incorrect'); return
        c['dbuser']=u
        await register(c); return
    if cmd=='NICK':
        if c['registered']:
            if not args: await send(c,numeric(c,'431',':No nickname given')); return
            new=args[0]
            if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`{}|]{1,30}',new): await send(c,numeric(c,'432',f'{new} :Erroneous nickname')); return
            if any(x is not c and x['nick'] and x['nick'].lower()==new.lower() for x in CONNS): await send(c,numeric(c,'433',f'{new} :Nickname is already in use')); return
            old=c['nick']; c['nick']=new; await send(c,f":{old}!{c['user']}@huddle NICK :{new}"); return
        if not args: await send(c,numeric(c,'431',':No nickname given')); return
        n=args[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`{}|]{1,30}',n): await send(c,numeric(c,'432',f'{n} :Erroneous nickname')); return
        if any(x is not c and x['nick'] and x['nick'].lower()==n.lower() for x in CONNS): await send(c,numeric(c,'433',f'{n} :Nickname is already in use')); return
        c['nick']=n
        if c['user'] and not c['dbuser']: await send(c,numeric(c,'464',':Password incorrect'))
        await register(c); return
    if cmd=='USER':
        if c['registered']: await send(c,numeric(c,'462',':You may not reregister')); return
        if not args: await send(c,numeric(c,'461','USER :Not enough parameters')); return
        c['user']=args[0]
        if not c['dbuser']: await send(c,numeric(c,'464',':Password incorrect'))
        await register(c); return
    if cmd=='PING':
        await send(c,':huddle PONG huddle :'+(args[0] if args else '')); return
    if cmd in ('PONG',): return
    if cmd=='QUIT': c['quit']=True; return
    if not c['registered']:
        if cmd in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'): await send(c,numeric(c,'451',':You have not registered'))
        else: await send(c,numeric(c,'421',f'{cmd} :Unknown command'))
        return
    if cmd=='JOIN':
        if not args: await send(c,numeric(c,'461','JOIN :Not enough parameters'))
        else: await join(c,args[0])
    elif cmd=='NAMES':
        name=args[0] if args else '*'; ch=channel_for(c['db'],name)
        if ch and ch['id'] in c['joined']: await names(c,ch,name)
        else: await send(c,numeric(c,'366',f'{name} :End of /NAMES list'))
    elif cmd=='WHO':
        await send(c,numeric(c,'315',f'{args[0] if args else "*"} :End of /WHO list'))
    elif cmd=='LIST':
        await send(c,numeric(c,'321','Channel :Users Name'))
        for x in c['db'].execute('SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ch.is_dm=0 ORDER BY ch.id'):
            if x['id'] in c['joined']:
                count=c['db'].execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(x['id'],)).fetchone()['n']
                await send(c,numeric(c,'322',f'#{x["slug"]}/{x["name"]} {count} :{x["topic"]}'))
        await send(c,numeric(c,'323',':End of /LIST'))
    elif cmd in ('TOPIC','MODE'):
        if not args: await send(c,numeric(c,'461',f'{cmd} :Not enough parameters')); return
        name=args[0]; ch=channel_for(c['db'],name)
        if cmd=='MODE' and not name.startswith('#'):
            await send(c,numeric(c,'221','+i')); return
        if not ch or ch['id'] not in c['joined']: await send(c,numeric(c,'403',f'{name} :No such channel')); return
        if cmd=='MODE': await send(c,numeric(c,'324',f'{name} +nt'))
        elif ch['topic']: await send(c,numeric(c,'332',f'{name} :{ch["topic"]}'))
        else: await send(c,numeric(c,'331',f'{name} :No topic is set'))
    elif cmd=='PRIVMSG':
        if len(args)<2: await send(c,numeric(c,'461','PRIVMSG :Not enough parameters')); return
        target,text=args[0],args[1]
        if not target.startswith('#'):
            await send(c,numeric(c,'401',f'{target} :No such nick/channel')); return
        ch=channel_for(c['db'],target)
        if ch is None or ch['id'] not in c['joined']:
            await send(c,numeric(c,'404',f'{target} :Cannot send to channel')); return
        if not text.strip():
            await send(c,numeric(c,'412',':No text to send')); return
        mid=irc_post(ch['id'],c['dbuser']['id'],text)
        if mid is None:
            await send(c,numeric(c,'404',f'{target} :Cannot send to channel')); return
        SENT[mid]=(c,c['nick']+'!'+c['user']+'@huddle')
        IRC_EVENTS.set()
    else:
        await send(c,numeric(c,'421',f'{cmd} :Unknown command'))

async def handle(reader,writer):
    c={'reader':reader,'writer':writer,'db':db(),'dbuser':None,'nick':None,'user':None,'registered':False,'joined':{},'quit':False}
    CONNS.append(c)
    try:
        while not c['quit']:
            line=await reader.readline()
            if not line: break
            cmd,args=parse_line(line.decode(errors='replace'))
            if cmd: await dispatch(c,cmd,args)
    finally:
        if c in CONNS: CONNS.remove(c)
        c['db'].close(); writer.close()
        try: await writer.wait_closed()
        except Exception: pass

async def main():
    global IRC_EVENTS
    asyncio.create_task(irc_tail())
    srv=await asyncio.start_server(handle,'0.0.0.0',6667,reuse_address=True)
    async with srv: await srv.serve_forever()

if __name__=='__main__':
    asyncio.run(main())

import asyncio,os,re
from core import db,tx,now,auth_user,role_of,is_ch_member,user_obj,emit
CONNS=[]; PARENT=os.getppid(); SENT={}; WAKE=asyncio.Event()
def parse(line):
    line=line.rstrip('\r\n')
    if line.startswith(':'): line=line.split(' ',1)[1] if ' ' in line else ''
    if not line:return '',[]
    p=line.split(' '); cmd=p.pop(0).upper(); args=[]; i=0
    while i<len(p):
        if p[i].startswith(':'): args.append(' '.join(p[i:])[1:]); break
        if p[i]!='':args.append(p[i])
        i+=1
    return cmd,args
async def send(w,x): w.write(((x if x.startswith(':') else ':huddle '+x)+'\r\n').encode()); await w.drain()
def prefix(c): return f"{c['nick']}!{c['user']}@huddle"
def find(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,chname=name[1:].split('/',1); c=db()
    return c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,chname)).fetchone()
async def welcome(c,w):
    n=c['nick']; u=c['user']
    for x in [f':huddle 001 {n} :Welcome to the Huddle IRC gateway {n}!{u}@huddle',f':huddle 002 {n} :Your host is huddle',f':huddle 003 {n} :This server was created today',f':huddle 004 {n} huddle huddle-1.0 o nt',f':huddle 005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server',f':huddle 422 {n} :MOTD File is missing']: await send(w,x)
async def names(c,w,ch):
    vals=' '.join(x['nick'] for x in CONNS if ch['id'] in x['joined'])
    await send(w,f'353 {c["nick"]} = {c["ircmap"]} :{vals}'); await send(w,f'366 {c["nick"]} {c["ircmap"]} :End of /NAMES list')

def irc_post(chid,uid,body):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone()
    if not ch or ch['is_archived'] or not __import__('core').can_access(c,chid,uid): return None
    with tx(c):
        t=now()
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(chid,uid,body,None,t))
        m=c.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone()
        for mid in __import__('core').resolve_mentions(c,chid,uid,body):
            c.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(m['id'],mid))
        m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
        eid,frame=emit(c,chid,'message.created',{'message':__import__('core').message_obj(c,m)})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,m['id']))
    return m['id']
async def deliver(row):
    import json
    try: frame=json.loads(row['payload'])
    except Exception: return
    if frame.get('type')!='message.created': return
    mid=frame.get('message',{}).get('id'); sent=SENT.pop(mid,None)
    m=frame.get('message',{}); author=m.get('author') or {}
    prefix=(sent[1] if sent else author.get('username','')+'!'+author.get('username','')+'@huddle')
    c=db(); ch=c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(row['channel_id'],)).fetchone()
    if not ch: return
    name=f'#{ch["slug"]}/{ch["name"]}'
    for conn in list(CONNS):
        if conn.get('reg') and row['channel_id'] in conn.get('joined',set()) and (not sent or conn is not sent[0]):
            for line in str(m.get('body','')).split('\n'):
                line=line.replace('\r','')
                if line: await send(conn['writer'],f':{prefix} PRIVMSG {name} :{line}')
async def tail_loop():
    c=db(); pos=c.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        try:
            await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear(); c=db()
        rows=c.execute('SELECT * FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
        for row in rows:
            pos=row['seq']; await deliver(row)
async def main_client(r,w):
    c={'userrow':None,'nick':None,'user':None,'reg':False,'joined':set(),'writer':w}
    CONNS.append(c)
    async def err(x): await send(w,x)
    try:
        while True:
            line=await r.readline()
            if not line: break
            cmd,a=parse(line.decode(errors='replace'))
            if not cmd: continue
            target=c['nick'] or '*'
            if cmd=='QUIT': break
            if cmd=='PASS':
                if c['reg']: await err(f'462 {target} :You may not reregister'); continue
                if not a: await err('461 * PASS :Not enough parameters'); continue
                u=auth_user(db(),a[0])
                if not u: await err('464 * :Password incorrect')
                else:c['userrow']=u
            elif cmd=='NICK':
                if not a: await err(f'431 {target} :No nickname given'); continue
                n=a[0]
                if not (1 <= len(n) <= 30 and all(ch in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-[]\\^{}|`' for ch in n)): await err(f'432 {target} {n} :Erroneous nickname'); continue
                if any(x is not c and x['nick'] and x['nick'].lower()==n.lower() for x in CONNS): await err(f'433 {target} {n} :Nickname is already in use'); continue
                old=c['nick']; c['nick']=n
                if c['reg']: await send(w,f':{old}!{c["user"]}@huddle NICK :{n}')
            elif cmd=='USER':
                if c['reg']: await err(f'462 {target} :You may not reregister'); continue
                if not a: await err(f'461 {target} USER :Not enough parameters'); continue
                c['user']=a[0]
            elif cmd=='PING':
                await send(w,f'PONG huddle :{a[-1] if a else ""}')
            elif cmd=='PONG': pass
            elif cmd not in ('PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):
                await err(f':huddle 421 {target} {cmd} :Unknown command'); continue
            elif cmd not in ('PASS','NICK','USER','PING','PONG','QUIT') and not c['reg']:
                await err(f':huddle 451 {target} :You have not registered'); continue
            elif cmd=='JOIN':
                if not a: await err(f'461 {target} JOIN :Not enough parameters'); continue
                for nm in a[0].split(','):
                    ch=find(nm)
                    if not ch: await err(f'403 {target} {nm} :No such channel'); continue
                    uid=c['userrow']['id']; d=db()
                    if ch['is_archived'] or ch['is_private'] and not is_ch_member(d,ch['id'],uid): await err(f'403 {target} {nm} :No such channel'); continue
                    if not is_ch_member(d,ch['id'],uid):
                        role=role_of(d,ch['workspace_id'],uid); ww=d.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
                        if role=='guest' or not role and ww['join_mode']!='open': await err(f'403 {target} {nm} :No such channel'); continue
                        with tx(d):
                            if not role:d.execute('INSERT INTO members VALUES(?,?,?,?)',(ch['workspace_id'],uid,'member',now()))
                            d.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],uid,now()))
                            emit(d,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(c['userrow'])})
                    c['joined'].add(ch['id']); c['ircmap']=nm; await send(w,f':{prefix(c)} JOIN {nm}'); await names(c,w,ch)
            elif cmd=='PRIVMSG':
                if len(a)<2: await err(f'461 {target} PRIVMSG :Not enough parameters'); continue
                dest,txt=a[0],a[1]
                if not txt.strip(): await err(f'412 {target} :No text to send'); continue
                if not dest.startswith('#'): await err(f'401 {target} {dest} :No such nick/channel'); continue
                ch=find(dest)
                if not ch or ch['id'] not in c['joined']: await err(f'404 {target} {dest} :Cannot send to channel'); continue
                mid=irc_post(ch['id'],c['userrow']['id'],txt)
                if mid is None: await err(f'404 {target} {dest} :Cannot send to channel'); continue
                SENT[mid]=(c,prefix(c)); WAKE.set()
            elif cmd=='NAMES':
                if not a: await send(w,f'366 {target} * :End of /NAMES list'); continue
                ch=find(a[0])
                if ch and ch['id'] in c['joined']: c['ircmap']=a[0]; await names(c,w,ch)
                else: await send(w,f'366 {target} {a[0]} :End of /NAMES list')
            elif cmd=='WHO': await send(w,f'315 {target} {a[0] if a else "*"} :End of /WHO list')
            elif cmd=='MODE':
                if not a: await err(f'461 {target} MODE :Not enough parameters')
                elif a[0].startswith('#'):
                    if a[0] in [c.get('ircmap')]: await send(w,f'324 {target} {a[0]} +nt')
                    else: await err(f'403 {target} {a[0]} :No such channel')
                else: await send(w,f'221 {target} +i')
            elif cmd=='TOPIC':
                if not a: await err(f'461 {target} TOPIC :Not enough parameters'); continue
                ch=find(a[0])
                if not ch or ch['id'] not in c['joined']: await err(f'403 {target} {a[0]} :No such channel')
                elif ch['topic']: await send(w,f'332 {target} {a[0]} :{ch["topic"]}')
                else: await send(w,f'331 {target} {a[0]} :No topic is set')
            elif cmd=='LIST':
                await send(w,f'321 {target} Channel :Users Name')
                d=db()
                for ch in d.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.is_dm=0 ORDER BY c.id'):
                    if is_ch_member(d,ch['id'],c['userrow']['id']):
                        n=d.execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(ch['id'],)).fetchone()['n']; await send(w,f'322 {target} #{ch["slug"]}/{ch["name"]} {n} :{ch["topic"]}')
                await send(w,f'323 {target} :End of /LIST')
            if not c['reg'] and cmd in ('NICK','USER') and c['nick'] and c['user'] and not c['userrow']:
                await err(f':huddle 464 {c["nick"]} :Password incorrect')
            elif not c['reg'] and c['userrow'] and c['nick'] and c['user']:
                c['reg']=True; await welcome(c,w)
    finally:
        
        if c in CONNS: CONNS.remove(c); w.close(); await w.wait_closed()
async def main():
    asyncio.create_task(watch())
    asyncio.create_task(tail_loop())
    s=await asyncio.start_server(main_client,'0.0.0.0',6667,reuse_address=True)
    async with s: await s.serve_forever()
async def watch():
    while True:
        await asyncio.sleep(.1)
        if os.getppid()!=PARENT: os._exit(0)
if __name__=='__main__': asyncio.run(main())

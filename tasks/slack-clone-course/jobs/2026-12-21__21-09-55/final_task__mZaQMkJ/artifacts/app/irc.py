import asyncio,os,re,traceback
import core
HOST='0.0.0.0'; PORT=6667
clients=[]
parent=os.getppid()
def parse_line(line):
    line=line.rstrip('\r\n')
    if line.startswith(':') and ' ' in line: line=line.split(' ',1)[1]
    if not line:return '',[]
    p=line.split(' '); cmd=p.pop(0).upper(); args=[]; i=0
    while i<len(p):
        if p[i].startswith(':'):
            args.append(' '.join([p[i][1:]]+p[i+1:])); break
        if p[i]!='': args.append(p[i])
        i+=1
    return cmd,args
def pref(c): return (c.get('nick') or '*')+'!'+(c.get('user_name') or '')+'@huddle'
async def send(c,line):
    try: c['w'].write((line+'\r\n').encode()); await c['w'].drain()
    except Exception: pass
async def numeric(c,n,rest):
    await send(c,':huddle %s %s %s'%(n,c.get('nick') or '*',rest))
def channel_name(r): return '#'+r['slug']+'/'+r['name']
def find_channel(name):
    if not isinstance(name,str) or not name.startswith('#') or '/' not in name[1:]: return None
    slug,n=name[1:].split('/',1)
    return core.CONN.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and c.is_dm=0',(slug,n)).fetchone()
async def register(c):
    if c['registered'] or not c.get('user') or not c.get('nick') or not c.get('user_name'): return
    c['registered']=True; n=c['nick']; u=c['user_name']
    await numeric(c,'001',':Welcome to the Huddle IRC gateway %s!%s@huddle'%(n,u))
    await numeric(c,'002',':Your host is huddle')
    await numeric(c,'003',':This server was created today')
    await numeric(c,'004','huddle huddle-1.0 o nt')
    await numeric(c,'005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server')
    await numeric(c,'422',':MOTD File is missing')
async def names(c,ch,name):
    ns=[]
    for x in list(clients):
        if x.get('registered') and ch['id'] in x['joined']: ns.append(x['nick'])
    await numeric(c,'353','= %s :%s'%(name,' '.join(ns)))
    await numeric(c,'366','%s :End of /NAMES list'%name)
async def join(c,name):
    ch=find_channel(name)
    if not ch: await numeric(c,'403','%s :No such channel'%name); return
    uid=c['user']['id']
    try:
        if ch['is_archived']: raise Exception()
        if ch['is_private'] and not core.is_ch_member(uid,ch['id']): raise Exception()
        role=core.role_of(uid,ch['workspace_id'])
        if not role:
            w=core.CONN.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
            if w['join_mode']!='open': raise Exception()
            with core.tx(): core.CONN.execute('insert or ignore into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],uid,'member',core.now()))
        if role=='guest': raise Exception()
        if not core.is_ch_member(uid,ch['id']):
            with core.tx():
                core.CONN.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(ch['id'],uid,core.now()))
                core.emit(ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(core.user_by_id(uid))})
    except Exception:
        await numeric(c,'403','%s :No such channel'%name); return
    c['joined'][ch['id']]=name
    await send(c,':%s JOIN %s'%(pref(c),name)); await names(c,ch,name)

IRC_WAKE=asyncio.Event()
IRC_SENT={}
def irc_post(channel_id,user_id,body):
    c=core.get_channel(channel_id)
    if c['is_archived'] or not core.can_access(user_id,channel_id): return None
    with core.tx():
        t=core.now()
        cur=core.CONN.execute('insert into messages(channel_id,author_id,body,parent_id,event_id,created_at,edited_at,deleted) values(?,?,?,?,?,?,?,0)',(channel_id,user_id,body,None,0,t,None))
        mid=cur.lastrowid
        mentions=core.resolve_mentions(body,c,user_id)
        for x in mentions: core.CONN.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,x))
        eid=core.head(channel_id)+1
        core.CONN.execute('update messages set event_id=? where id=?',(eid,mid))
        r=core.CONN.execute('select * from messages where id=?',(mid,)).fetchone()
        core.mark_emitted()
        frame={'type':'message.created','event_id':eid,'channel_id':channel_id,'message':core.message_obj(r)}
        core.CONN.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(channel_id,eid,'message.created',__import__('json').dumps(frame)))
    IRC_WAKE.set()
    return mid
async def deliver(row):
    import json
    try: frame=json.loads(row['payload'])
    except Exception: return
    if frame.get('type')!='message.created': return
    m=frame.get('message') or {}; mid=m.get('id'); source=IRC_SENT.pop(mid,None)
    if source: sender,prefix=source
    else:
        u=m.get('author') or {}; prefix=str(u.get('username',''))+'!'+str(u.get('username',''))+'@huddle'; sender=None
    ch=core.get_channel(row['channel_id'])
    w=core.CONN.execute('select slug from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    name='#'+w['slug']+'/'+ch['name']
    body=m.get('body','')
    for c in list(clients):
        if c is sender or not c.get('registered') or ch['id'] not in c.get('joined',{}): continue
        for line in body.splitlines():
            line=line.replace('\\r','')
            if line: await send(c,':%s PRIVMSG %s :%s'%(prefix,name,line))
async def irc_tail():
    pos=core.CONN.execute('select coalesce(max(seq),0) n from events').fetchone()['n']
    while True:
        try:
            try: await asyncio.wait_for(IRC_WAKE.wait(),.1)
            except asyncio.TimeoutError: pass
            IRC_WAKE.clear()
            rows=core.CONN.execute('select * from events where seq>? order by seq',(pos,)).fetchall()
            for row in rows:
                pos=row['seq']
                if row['kind']=='message.created': await deliver(row)
        except Exception:
            traceback.print_exc()
            await asyncio.sleep(.01)
async def dispatch(c,cmd,a):
    if cmd=='PASS':
        if c['registered']: await numeric(c,'462',':You may not reregister'); return
        if not a: await numeric(c,'461','* PASS :Not enough parameters'); return
        r=core.CONN.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(a[0],)).fetchone()
        if not r: await numeric(c,'464','* :Password incorrect')
        else: c['user']=r
        await register(c); return
    if cmd=='NICK':
        if not a: await numeric(c,'431',':No nickname given'); return
        n=a[0]
        if not (1<=len(n)<=30 and all(ch.isalnum() or ch in '_-[]\\^{}|`' for ch in n)): await numeric(c,'432','%s :Erroneous nickname'%n); return
        if any(x is not c and x.get('nick','').lower()==n.lower() for x in clients): await numeric(c,'433','%s :Nickname is already in use'%n); return
        old=c.get('nick'); c['nick']=n
        if c['registered'] and old: await send(c,':%s NICK :%s'%(pref(dict(c,nick=old)),n))
        if not c.get('user') and c.get('user_name'): await numeric(c,'464',':Password incorrect')
        await register(c); return
    if cmd=='USER':
        if c['registered']: await numeric(c,'462',':You may not reregister'); return
        if not a: await numeric(c,'461','* USER :Not enough parameters'); return
        c['user_name']=a[0]; await register(c); return
    if cmd=='PING':
        await send(c,':huddle PONG huddle :'+(a[-1] if a else '')); return
    if cmd=='PONG': return
    if cmd=='QUIT': c['quit']=True; return
    if cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):
        await numeric(c,'421','%s :Unknown command'%cmd); return
    if not c['registered']:
        await numeric(c,'451',':You have not registered'); return
    if cmd=='JOIN':
        if not a: await numeric(c,'461','JOIN :Not enough parameters'); return
        for name in a[0].split(','): await join(c,name)
    elif cmd=='PRIVMSG':
        if len(a)<2: await numeric(c,'461','PRIVMSG :Not enough parameters'); return
        target,text=a[0],a[1]
        if not text.strip(): await numeric(c,'412',':No text to send'); return
        if not target.startswith('#'): await numeric(c,'401','%s :No such nick/channel'%target); return
        ch=find_channel(target)
        if not ch or ch['id'] not in c['joined']: await numeric(c,'404','%s :Cannot send to channel'%target); return
        mid=irc_post(ch['id'],c['user']['id'],text)
        if mid is None: await numeric(c,'404','%s :Cannot send to channel'%target); return
        IRC_SENT[mid]=(c,pref(c))
    elif cmd=='NAMES':
        name=a[0] if a else '*'; ch=find_channel(name)
        if ch and ch['id'] in c['joined']: await names(c,ch,name)
        else: await numeric(c,'366','%s :End of /NAMES list'%name)
    elif cmd=='WHO':
        await numeric(c,'315','%s :End of /WHO list'%(a[0] if a else '*'))
    elif cmd=='LIST':
        await numeric(c,'321','Channel :Users Name')
        rows=core.CONN.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.is_dm=0 order by c.id').fetchall()
        for r in rows:
            if r['id'] in c['joined']:
                count=core.CONN.execute('select count(*) n from channel_members where channel_id=?',(r['id'],)).fetchone()['n']
                await numeric(c,'322','%s %s :%s'%(channel_name(r),count,r['topic'] or ''))
        await numeric(c,'323',':End of /LIST')
    elif cmd=='TOPIC':
        if not a: await numeric(c,'461','TOPIC :Not enough parameters'); return
        ch=find_channel(a[0])
        if not ch or ch['id'] not in c['joined']: await numeric(c,'403','%s :No such channel'%a[0])
        elif ch['topic']: await numeric(c,'332','%s :%s'%(a[0],ch['topic']))
        else: await numeric(c,'331','%s :No topic is set'%a[0])
    elif cmd=='MODE':
        if not a: await numeric(c,'461','MODE :Not enough parameters'); return
        ch=find_channel(a[0])
        if ch and ch['id'] in c['joined']: await numeric(c,'324','%s +nt'%a[0])
        elif a[0].startswith('#'): await numeric(c,'403','%s :No such channel'%a[0])
        else: await numeric(c,'221','+i')
async def handle(reader,writer):
    c={'r':reader,'w':writer,'nick':None,'user_name':None,'user':None,'registered':False,'joined':{},'quit':False}; clients.append(c)
    try:
        while not c['quit']:
            line=await reader.readline()
            if not line: break
            cmd,a=parse_line(line.decode(errors='replace'))
            await dispatch(c,cmd,a)
    finally:
        if c in clients: clients.remove(c)
        writer.close()
        try: await writer.wait_closed()
        except Exception: pass
async def parent_watch():
    while True:
        if os.getppid()!=parent: os._exit(0)
        await asyncio.sleep(.1)
async def main():
    asyncio.create_task(parent_watch())
    asyncio.create_task(irc_tail())
    srv=await asyncio.start_server(handle,HOST,PORT,reuse_address=True)
    async with srv: await srv.serve_forever()
if __name__=='__main__': asyncio.run(main())

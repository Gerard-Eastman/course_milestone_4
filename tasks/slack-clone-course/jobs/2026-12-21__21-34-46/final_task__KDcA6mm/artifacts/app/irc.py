import asyncio, os, sys, re
from core import db, tx, now, role_of, emit, user_obj, message_obj, can_access, resolve_mentions
CONNS=[]
IRC_WAKE=asyncio.Event()
IRC_SOURCES={}
PARENT=os.getppid()
def parse_line(line):
    line=line.rstrip('\r\n')
    if line.startswith(':') and ' ' in line: line=line.split(' ',1)[1]
    if not line:return None,[]
    parts=line.split(' ')
    cmd=parts.pop(0).upper(); out=[]; i=0
    while i<len(parts):
        if parts[i].startswith(':'):
            out.append(' '.join(parts[i:])[1:]); break
        if parts[i]!='':out.append(parts[i])
        i+=1
    return cmd,out
def find_channel(name):
    if not name.startswith('#') or '/' not in name:return None
    slug,cn=name[1:].split('/',1)
    c=db(); r=c.execute('SELECT c.*,w.slug,w.name wname FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,cn)).fetchone(); c.close(); return r
async def send(x,line): x['writer'].write(line.encode()+b'\r\n'); await x['writer'].drain()
async def numeric(x,code,rest):
    await send(x,':huddle %s %s %s'%(code,x.get('nick') or '*',rest))
async def registered(x):
    if x['nick'] and x['username'] and not x['user'] and not x['registered']:
        return await numeric(x,'464',':Password incorrect')
    if x['user'] and x['nick'] and x['username'] and not x['registered']:
        x['registered']=True; n=x['nick']; u=x['username']
        for code,rest in [('001',':Welcome to the Huddle IRC gateway %s!%s@huddle'%(n,u)),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]: await numeric(x,code,rest)
async def names(x,ch,name):
    vals=[]
    for y in list(CONNS):
        if y.get('registered') and ch['id'] in y['joined']: vals.append(y['nick'])
    await numeric(x,'353','= %s :%s'%(name,' '.join(vals)))
    await numeric(x,'366','%s :End of /NAMES list'%name)
async def join(x,namestr):
    for name in namestr.split(','):
        ch=find_channel(name)
        if not ch: await numeric(x,'403','%s :No such channel'%name); continue
        c=db(); member=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],x['user']['id'])).fetchone(); role=role_of(c,ch['workspace_id'],x['user']['id']); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); archived=ch['is_archived']; c.close()
        ok=bool(member)
        if not ok and not archived and not ch['is_private'] and role!='guest' and (role or w['join_mode']=='open'):
            c=db()
            with tx(c):
                if not role:c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(ch['workspace_id'],x['user']['id'],'member',now()))
                if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],x['user']['id'])).fetchone():
                    c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],x['user']['id'],now()))
                    u=c.execute('SELECT * FROM users WHERE id=?',(x['user']['id'],)).fetchone()
                    emit(c,ch['id'],'member.joined',{'user_id':x['user']['id'],'user':user_obj(u)})
            c.close(); ok=True
        if not ok: await numeric(x,'403','%s :No such channel'%name); continue
        x['joined'][ch['id']]=name
        await send(x,':%s!%s@huddle JOIN %s'%(x['nick'],x['username'],name)); await names(x,ch,name)
def irc_post(chid,uid,body):
    c=db()
    ch=c.execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone()
    if not ch or ch['is_archived'] or not can_access(c,chid,uid):
        c.close(); return None
    with tx(c):
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(chid,uid,body,None,now()))
        r=c.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone()
        for mid in resolve_mentions(c,body,uid,chid,ch['workspace_id']):
            if int(mid)!=int(uid): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],mid))
        m=message_obj(c,r)
        ev=emit(c,chid,'message.created',{'message':m})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(ev['event_id'],r['id']))
        mid=r['id']
    c.close(); return mid

async def deliver(row):
    import json
    frame=json.loads(row['payload'])
    if frame.get('type')!='message.created': return
    msg=frame.get('message') or {}; mid=msg.get('id')
    source=IRC_SOURCES.pop(mid,None)
    prefix=source[1] if source else None
    if not prefix:
        c=db(); u=c.execute('SELECT username FROM users WHERE id=?',(msg.get('author_id'),)).fetchone(); c.close()
        if not u:return
        prefix=u['username']+'!'+u['username']+'@huddle'
    for y in list(CONNS):
        if y.get('registered') and row['channel_id'] in y.get('joined',{}) and (not source or y is not source[0]):
            name=y['joined'][row['channel_id']]
            for line in str(msg.get('body','')).split('\n'):
                line=line.replace('\\r','')
                if line: await send(y,':%s PRIVMSG %s :%s'%(prefix,name,line))

async def irc_tail():
    c=db(); pos=c.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]; c.close()
    while True:
        try:
            try: await asyncio.wait_for(IRC_WAKE.wait(),0.1)
            except asyncio.TimeoutError: pass
            IRC_WAKE.clear()
            c=db(); rows=c.execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall(); c.close()
            for row in rows:
                pos=row['seq']; await deliver(row)
        except asyncio.CancelledError: return
        except Exception: await asyncio.sleep(0.1)

async def dispatch(x,cmd,a):
    if cmd=='PASS':
        if x['registered']: return await numeric(x,'462',':You may not reregister')
        if not a: return await numeric(x,'461','PASS :Not enough parameters')
        c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(a[0],)).fetchone(); c.close()
        if not r:return await numeric(x,'464',':Password incorrect')
        x['user']=r; return await registered(x)
    if cmd=='NICK':
        if not a:return await numeric(x,'431',':No nickname given')
        n=a[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`\{\}\|]{1,30}',n):return await numeric(x,'432','%s :Erroneous nickname'%n)
        if any(y is not x and y.get('nick','').lower()==n.lower() for y in CONNS):return await numeric(x,'433','%s :Nickname is already in use'%n)
        old=x.get('nick'); x['nick']=n
        if x['registered']:return await send(x,':%s!%s@huddle NICK :%s'%(old,x['username'],n))
        await registered(x); return
    if cmd=='USER':
        if x['registered']:return await numeric(x,'462',':You may not reregister')
        if not a:return await numeric(x,'461','USER :Not enough parameters')
        x['username']=a[0]; await registered(x); return
    if cmd=='PING':
        return await send(x,':huddle PONG huddle :%s'%(' '.join(a)))
    if cmd in ('PONG','QUIT'): return
    if cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):return await numeric(x,'421','%s :Unknown command'%cmd)
    if not x['registered']:return await numeric(x,'451',':You have not registered')
    if cmd=='PRIVMSG':
        if len(a)<2:return await numeric(x,'461','PRIVMSG :Not enough parameters')
        target,body=a[0],a[1]
        if not body.strip():return await numeric(x,'412',':No text to send')
        if not target.startswith('#'):return await numeric(x,'401','%s :No such nick/channel'%target)
        ch=find_channel(target)
        if not ch or ch['id'] not in x['joined']:return await numeric(x,'404','%s :Cannot send to channel'%target)
        mid=irc_post(ch['id'],x['user']['id'],body)
        if mid is None:return await numeric(x,'404','%s :Cannot send to channel'%target)
        IRC_SOURCES[mid]=(x,x['nick']+'!'+x['username']+'@huddle')
        IRC_WAKE.set()
        return
    if cmd=='JOIN':
        if not a:return await numeric(x,'461','JOIN :Not enough parameters')
        return await join(x,a[0])
    if cmd=='NAMES':
        if not a:return await numeric(x,'366','* :End of /NAMES list')
        ch=find_channel(a[0])
        if not ch or ch['id'] not in x['joined']:return await numeric(x,'366','%s :End of /NAMES list'%a[0])
        return await names(x,ch,a[0])
    if cmd=='WHO':return await numeric(x,'315','%s :End of /WHO list'% (a[0] if a else '*'))
    if cmd=='LIST':
        await numeric(x,'321','Channel :Users Name'); c=db(); rows=c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id JOIN channel_members cm ON cm.channel_id=c.id WHERE cm.user_id=? ORDER BY c.id',(x['user']['id'],)).fetchall()
        for r in rows: await numeric(x,'322','#%s/%s %s :%s'%(r['slug'],r['name'],c.execute('SELECT COUNT(*) FROM channel_members WHERE channel_id=?',(r['id'],)).fetchone()[0],r['topic']))
        c.close(); return await numeric(x,'323',':End of /LIST')
    if cmd in ('TOPIC','MODE'):
        if not a:return await numeric(x,'461',cmd+' :Not enough parameters')
        if cmd=='MODE' and '/' not in a[0]:return await numeric(x,'221','+i')
        ch=find_channel(a[0])
        if not ch or ch['id'] not in x['joined']:return await numeric(x,'403','%s :No such channel'%a[0])
        if cmd=='TOPIC':return await numeric(x,'331','%s :No topic is set'%a[0]) if not ch['topic'] else await numeric(x,'332','%s :%s'%(a[0],ch['topic']))
        return await numeric(x,'324','%s +nt'%a[0])
async def handle(reader,writer):
    x={'reader':reader,'writer':writer,'user':None,'nick':None,'username':None,'registered':False,'joined':{}}
    CONNS.append(x)
    try:
        while True:
            line=await reader.readline()
            if not line:break
            cmd,a=parse_line(line.decode('utf-8','replace'))
            if not cmd:continue
            if cmd=='QUIT':break
            await dispatch(x,cmd,a)
    finally:
        if x in CONNS: CONNS.remove(x)
        writer.close()
        await writer.wait_closed()
async def main():
    asyncio.create_task(irc_tail())
    s=await asyncio.start_server(handle,'0.0.0.0',6667,reuse_address=True)
    async with s: await s.serve_forever()
if __name__=='__main__': asyncio.run(main())

import asyncio, os, sys, signal
import core
CONNS=set()
KNOWN={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
def parse_line(line):
    if isinstance(line,(bytes,bytearray)): line=line.decode('utf-8','replace')
    line=line.rstrip('\r\n')
    if line.startswith(':') and ' ' in line: line=line.split(' ',1)[1]
    if not line:return None,[]
    parts=[];rest=line
    while rest:
        if rest.startswith(':'):
            parts.append(rest[1:]);break
        if ' ' in rest:
            a,rest=rest.split(' ',1)
            if a:parts.append(a)
            rest=rest.lstrip()
        else:
            parts.append(rest);break
    return (parts[0].upper(),parts[1:]) if parts else (None,[])
def target(c): return c.nick or '*'
async def send(c,line): c.writer.write((':huddle '+line+'\r\n').encode()); await c.writer.drain()
async def numeric(c,code,rest): await send(c,f'{code} {target(c)} {rest}')
def prefix(c): return f':{c.nick}!{c.user_name}@huddle'
def find_channel(name):
    if not isinstance(name,str) or not name.startswith('#') or '/' not in name[1:]: return None
    slug,chname=name[1:].split('/',1)
    if not slug or not chname:return None
    return core.db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,chname)).fetchone()
async def try_register(c):
    if c.registered:return
    if not c.nick or not c.user_name:return
    if c.user is None:
        await numeric(c,464,':Password incorrect')
        return
    c.registered=True
    await send(c,f'001 {c.nick} :Welcome to the Huddle IRC gateway {c.nick}!{c.user_name}@huddle')
    await send(c,f'002 {c.nick} :Your host is huddle')
    await send(c,f'003 {c.nick} :This server was created today')
    await send(c,f'004 {c.nick} huddle huddle-1.0 o nt')
    await send(c,f'005 {c.nick} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server')
    await send(c,f'422 {c.nick} :MOTD File is missing')
async def names(c,ch,name):
    vals=[]
    for x in list(CONNS):
        if x.registered and ch['id'] in x.joined: vals.append(x.nick)
    await send(c,f'353 {c.nick} = {name} :{" ".join(vals)}')
    await send(c,f'366 {c.nick} {name} :End of /NAMES list')
async def do_join(c,namestr):
    for name in namestr.split(','):
        ch=find_channel(name)
        if not ch:
            await numeric(c,403,f'{name} :No such channel');continue
        d=core.db(); uid=c.user['id']
        if ch['is_archived'] or ch['is_private'] or ch['is_dm']:
            if not d.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone():
                await numeric(c,403,f'{name} :No such channel');continue
        else:
            role=d.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],uid)).fetchone()
            cm=d.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
            if not cm and (role and role['role']=='guest' or (not role and d.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['join_mode']=='invite_only')):
                await numeric(c,403,f'{name} :No such channel');continue
            if not cm:
                with core.tx() as x:
                    if not role:x.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(ch['workspace_id'],uid,'member',core.now()))
                    x.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,core.now()))
                    u=x.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
                    core.emit(x,ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(u)})
        c.joined[ch['id']]=name
        c.writer.write((f'{prefix(c)} JOIN {name}\r\n').encode());await c.writer.drain()
        await names(c,ch,name)
IRC_SENT={}
IRC_WAKE=asyncio.Event()
async def irc_post(cid,uid,body):
    with core.tx() as x:
        ch=x.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch or ch['is_archived'] or not core.can_access(x,ch,uid): return None
        mid=x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(cid,uid,body,None,core.now())).lastrowid
        for muid in core.resolve_mentions(x,body,ch['workspace_id'],cid,uid):
            x.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,muid))
        r=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        mo=core.message_obj(x,r)
        eid,_=core.emit(x,cid,'message.created',{'message':mo})
        x.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
    return mid
async def deliver(row):
    import json
    f=json.loads(row['payload'])
    if f.get('type')!='message.created': return
    m=f.get('message') or {}; sender,prefix=IRC_SENT.pop(m.get('id'),(None,None))
    if not prefix:
        u=core.db().execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone()
        prefix=(u['username']+'!'+u['username']+'@huddle') if u else 'huddle!huddle@huddle'
    ch=core.db().execute('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(row['channel_id'],)).fetchone()
    if not ch:return
    target='#'+ch['slug']+'/'+ch['name']
    for x in list(CONNS):
        if x is sender or not x.registered or row['channel_id'] not in x.joined: continue
        for line in str(m.get('body','')).split('\n'):
            line=line.replace('\r','')
            if line:
                try:
                    x.writer.write((f':{prefix} PRIVMSG {target} :{line}\r\n').encode())
                    await x.writer.drain()
                except Exception: pass
async def irc_tail():
    import json
    c=core.db(); pos=c.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        try: await asyncio.wait_for(IRC_WAKE.wait(),timeout=.1)
        except asyncio.TimeoutError: pass
        IRC_WAKE.clear()
        try:
            rows=core.db().execute('SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            for row in rows:
                pos=row['seq']
                if row['channel_id'] and json.loads(row['payload']).get('type')=='message.created': await deliver(row)
        except Exception: pass
async def dispatch(c,cmd,args):
    if cmd not in KNOWN: await numeric(c,421,f'{cmd} :Unknown command');return
    if cmd=='QUIT': c.closed=True;return
    if cmd=='PING':
        await send(c,'PONG huddle :'+(args[0] if args else ''));return
    if cmd=='PONG':return
    if cmd=='PASS':
        if c.registered: await numeric(c,462,':You may not reregister');return
        if not args: await numeric(c,461,'PASS :Not enough parameters');return
        r=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(args[0],)).fetchone()
        if not r: await send(c,'464 * :Password incorrect')
        else:c.user=r
        await try_register(c);return
    if cmd=='NICK':
        if not args:await numeric(c,431,':No nickname given');return
        n=args[0]
        if not __import__('re').fullmatch(r'[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}',n):await numeric(c,432,f'{n} :Erroneous nickname');return
        if any(x is not c and x.nick and x.nick.lower()==n.lower() for x in CONNS):await numeric(c,433,f'{n} :Nickname is already in use');return
        old=c.nick;c.nick=n
        if c.registered and old:
            c.writer.write((f':{old}!{c.user_name}@huddle NICK :{n}\r\n').encode());await c.writer.drain()
        await try_register(c);return
    if cmd=='USER':
        if c.registered:await numeric(c,462,':You may not reregister');return
        if not args:await numeric(c,461,'USER :Not enough parameters');return
        c.user_name=args[0];await try_register(c);return
    if not c.registered:
        if cmd in {'JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}:await numeric(c,451,':You have not registered')
        return
    if cmd=='JOIN':
        if not args:await numeric(c,461,'JOIN :Not enough parameters')
        else:await do_join(c,args[0])
    elif cmd=='PRIVMSG':
        if len(args)<2:
            await numeric(c,461,'PRIVMSG :Not enough parameters'); return
        target_name,body=args[0],args[1]
        if not target_name.startswith('#'):
            await numeric(c,401,f'{target_name} :No such nick/channel'); return
        ch=find_channel(target_name)
        if not ch or ch['id'] not in c.joined:
            await numeric(c,404,f'{target_name} :Cannot send to channel'); return
        if not body.strip():
            await numeric(c,412,':No text to send'); return
        mid=await irc_post(ch['id'],c.user['id'],body)
        if mid is None:
            await numeric(c,404,f'{target_name} :Cannot send to channel'); return
        IRC_SENT[mid]=(c,f'{c.nick}!{c.user_name}@huddle')
        IRC_WAKE.set()
    elif cmd=='NAMES':
        if not args:await send(c,f'366 {c.nick} * :End of /NAMES list');return
        ch=find_channel(args[0])
        if not ch or ch['id'] not in c.joined: await send(c,f'366 {c.nick} {args[0]} :End of /NAMES list')
        else:await names(c,ch,args[0])
    elif cmd=='WHO':
        await send(c,f'315 {c.nick} {args[0] if args else "*"} :End of /WHO list')
    elif cmd=='LIST':
        await send(c,f'321 {c.nick} Channel :Users Name')
        for ch in core.db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id IN (SELECT channel_id FROM channel_members WHERE user_id=?) ORDER BY c.id',(c.user['id'],)):
            n=f'#{ch["slug"]}/{ch["name"]}'; count=core.db().execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(ch['id'],)).fetchone()['n']
            await send(c,f'322 {c.nick} {n} {count} :{ch["topic"]}')
        await send(c,f'323 {c.nick} :End of /LIST')
    elif cmd in ('TOPIC','MODE'):
        if not args:await numeric(c,461,f'{cmd} :Not enough parameters');return
        if cmd=='MODE' and not args[0].startswith('#') and args[0].lower()==c.nick.lower():await send(c,f'221 {c.nick} +i');return
        ch=find_channel(args[0])
        if not ch or ch['id'] not in c.joined:await numeric(c,403,f'{args[0]} :No such channel')
        elif cmd=='MODE':await send(c,f'324 {c.nick} {args[0]} +nt')
        elif ch['topic']:await send(c,f'332 {c.nick} {args[0]} :{ch["topic"]}')
        else:await send(c,f'331 {c.nick} {args[0]} :No topic is set')
async def handle_client(reader,writer):
    class C:pass
    c=C();c.reader=reader;c.writer=writer;c.user=None;c.nick=None;c.user_name=None;c.registered=False;c.joined={};c.closed=False;CONNS.add(c)
    try:
        while not c.closed:
            line=await reader.readline()
            if not line:break
            cmd,args=parse_line(line)
            if cmd:await dispatch(c,cmd,args)
    except Exception:pass
    finally:CONNS.discard(c);writer.close();await writer.wait_closed()
async def parent_watch():
    p=os.getppid()
    while os.getppid()==p:await asyncio.sleep(.1)
    os._exit(0)
async def main():
    asyncio.create_task(parent_watch())
    asyncio.create_task(irc_tail())
    srv=await asyncio.start_server(handle_client,'0.0.0.0',6667,reuse_address=True)
    async with srv:await srv.serve_forever()
if __name__=='__main__':asyncio.run(main())

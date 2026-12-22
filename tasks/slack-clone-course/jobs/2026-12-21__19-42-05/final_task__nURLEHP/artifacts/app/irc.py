import asyncio,os,sqlite3,re
import core
HOST='0.0.0.0'; PORT=6667; clients=set()
def parse_line(line):
    line=line.rstrip('\r\n')
    if not line:return None,[]
    if line.startswith(':') and ' ' in line:line=line.split(' ',1)[1]
    if ' :' in line:
        a,b=line.split(' :',1); parts=a.split(); parts.append(b)
    else: parts=line.split()
    return (parts[0].upper(),parts[1:]) if parts else (None,[])
def dbrow(sql,args=()):
    c=core.db(); r=c.execute(sql,args).fetchall(); c.close(); return r
async def send(c,line): c.w.write((':huddle '+line+'\r\n').encode()); await c.w.drain()
def target(c):return c.nick or '*'
def prefix(c):return f':{c.nick}!{c.username}@huddle'
def valid_token(t):
    r=dbrow('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,)); return r[0] if r else None
def find(name):
    if not isinstance(name,str) or not name.startswith('#') or '/' not in name:return None
    slug,chname=name[1:].split('/',1)
    r=dbrow('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,chname))
    return r[0] if r else None
def nicks(cid):
    return ' '.join(x.nick for x in clients if x.registered and cid in x.joined and x.nick)
async def register(c):
    if c.registered:return
    if not c.userrow:
        if c.nick and c.username and not getattr(c,'pass_warned',False):
            c.pass_warned=True
            await send(c,f'464 {c.nick} :Password incorrect')
        return
    if not c.nick or not c.username:return
    c.registered=True
    n=c.nick
    await send(c,f'001 {n} :Welcome to the Huddle IRC gateway {n}!{c.username}@huddle')
    await send(c,f'002 {n} :Your host is huddle')
    await send(c,f'003 {n} :This server was created today')
    await send(c,f'004 {n} huddle huddle-1.0 o nt')
    await send(c,f'005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server')
    await send(c,f'422 {n} :MOTD File is missing')
async def names(c,ch):
    await send(c,f'353 {c.nick} = {ch["irc"]} :{nicks(ch["id"])}')
    await send(c,f'366 {c.nick} {ch["irc"]} :End of /NAMES list')
async def join(c,name):
    ch=find(name)
    if not ch: await send(c,f'403 {c.nick} {name} :No such channel'); return
    x=core.db(); w=x.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    uid=c.userrow['id']; cm=x.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
    allowed=bool(cm)
    if ch['is_archived']: allowed=False
    elif ch['is_private']: allowed=bool(cm)
    elif not allowed:
        role=x.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],uid)).fetchone()
        if role and role['role'] in ('owner','admin','member') and w['join_mode']=='open' or role and role['role'] in ('owner','admin','member'):
            with core.tx(x):
                if not x.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): x.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
                if not cm:
                    x.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],uid,core.now())); core.emit(x,ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(c.userrow)})
            allowed=True
        elif w['join_mode']=='open':
            with core.tx(x):
                x.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
                if not cm:
                    x.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],uid,core.now())); core.emit(x,ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(c.userrow)})
            allowed=True
    x.close()
    if not allowed: await send(c,f'403 {c.nick} {name} :No such channel'); return
    c.joined[ch['id']]=name; ch=dict(ch); ch['irc']=name
    c.w.write((prefix(c)+' JOIN '+name+'\r\n').encode()); await c.w.drain(); await names(c,ch)

async def irc_post(c,ch,body):
    x=core.db(); row=x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    if not row or row['is_archived'] or not core.can_access(x,row,c.userrow['id']): x.close(); return None
    with core.tx(x):
        eid=core.emit(x,row['id'],'message.created',{})
        x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,event_id,created_at) VALUES(?,?,?,?,?,?)',(row['id'],c.userrow['id'],body,None,eid,core.now()))
        mid=x.execute('SELECT last_insert_rowid() n').fetchone()['n']
        for uid in core.resolve_mentions(x,row['id'],body,c.userrow['id'],row['workspace_id']): x.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,uid))
        mr=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        frame={'type':'message.created','event_id':eid,'channel_id':row['id'],'message':core.message_obj(x,mr)}
        x.execute('UPDATE events SET payload=? WHERE channel_id=? AND event_id=?',(__import__('json').dumps(frame),row['id'],eid))
    x.close(); return mid
async def irc_tail():
    x=core.db(); pos=x.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']; x.close()
    while True:
        try:
            x=core.db(); rows=x.execute("SELECT seq,channel_id,payload FROM events WHERE seq>? AND kind='message.created' ORDER BY seq",(pos,)).fetchall()
            for r in rows:
                pos=r['seq']; f=__import__('json').loads(r['payload']); m=f.get('message',{}); body=m.get('body','')
                ch=dbrow('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(r['channel_id'],))
                if not ch: continue
                name='#'+ch[0]['slug']+'/'+ch[0]['name']; sender=None
                for q in list(clients):
                    if q.joined.get(r['channel_id']) and q is not sender:
                        prefix=(q.nick+'!'+q.username+'@huddle') if sender is q else (m.get('author',{}).get('username','user')+'!'+m.get('author',{}).get('username','user')+'@huddle')
                        for line in body.split('\\n'):
                            line=line.replace('\\r','')
                            if line:q.w.write((f':{prefix} PRIVMSG {name} :{line}\\r\\n').encode()); await q.w.drain()
            x.close()
        except Exception: pass
        await asyncio.sleep(.1)
async def dispatch(c,cmd,args):
    if cmd=='PASS':
        if c.registered: await send(c,f'462 {target(c)} :You may not reregister'); return
        if not args: await send(c,'461 * PASS :Not enough parameters'); return
        u=valid_token(args[0])
        if not u: await send(c,'464 * :Password incorrect')
        else:c.userrow=u
    elif cmd=='NICK':
        if not args: await send(c,f'431 {target(c)} :No nickname given'); return
        n=args[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\\^`{}|]{1,30}',n):await send(c,f'432 {target(c)} {n} :Erroneous nickname');return
        if any(x is not c and x.nick and x.nick.lower()==n.lower() for x in clients):await send(c,f'433 {target(c)} {n} :Nickname is already in use');return
        old=c.nick;c.nick=n
        if c.registered:
            c.w.write((f':{old}!{c.username}@huddle NICK :{n}\r\n').encode()); await c.w.drain()
    elif cmd=='USER':
        if c.registered: await send(c,f'462 {c.nick} :You may not reregister'); return
        if not args: await send(c,f'461 {target(c)} USER :Not enough parameters'); return
        c.username=args[0]
    elif cmd=='PING':
        await send(c,'PONG huddle :'+(args[-1] if args else ''))
    elif cmd=='PONG':return
    elif cmd=='QUIT':raise ConnectionError()
    elif cmd in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE') and not c.registered:
        await send(c,f'451 {target(c)} :You have not registered')
    elif cmd=='JOIN':
        if not args:await send(c,f'461 {c.nick} JOIN :Not enough parameters');return
        for n in args[0].split(','):await join(c,n)
    elif cmd=='NAMES':
        if not args:await send(c,f'366 {c.nick} * :End of /NAMES list');return
        ch=find(args[0])
        if ch and ch['id'] in c.joined:
            d=dict(ch);d['irc']=args[0];await names(c,d)
        else:await send(c,f'366 {c.nick} {args[0]} :End of /NAMES list')
    elif cmd=='WHO':await send(c,f'315 {c.nick} {args[0] if args else "*"} :End of /WHO list')
    elif cmd=='LIST':
        await send(c,f'321 {c.nick} Channel :Users Name')
        for ch in dbrow('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id ORDER BY c.id'):
            if ch['id'] in c.joined:
                count=dbrow('SELECT count(*) n FROM channel_members WHERE channel_id=?',(ch['id'],))[0]['n']; await send(c,f'322 {c.nick} #{ch["slug"]}/{ch["name"]} {count} :{ch["topic"]}')
        await send(c,f'323 {c.nick} :End of /LIST')
    elif cmd in ('TOPIC','MODE'):
        if not args:await send(c,f'461 {c.nick} {cmd} :Not enough parameters');return
        ch=find(args[0])
        if cmd=='MODE' and not ch:
            if args[0].startswith('#'): await send(c,f'403 {c.nick} {args[0]} :No such channel')
            else: await send(c,f'221 {c.nick} +i')
            return
        if not ch or ch['id'] not in c.joined:await send(c,f'403 {c.nick} {args[0]} :No such channel');return
        if cmd=='TOPIC':
            await send(c,f'332 {c.nick} {args[0]} :{ch["topic"]}' if ch['topic'] else f'331 {c.nick} {args[0]} :No topic is set')
        else:await send(c,f'324 {c.nick} {args[0]} +nt')
    elif cmd=='PRIVMSG':
        if len(args)<2: await send(c,f'461 {c.nick} PRIVMSG :Not enough parameters'); return
        dest, text=args[0],args[1]
        if not text.strip(): await send(c,f'412 {c.nick} :No text to send'); return
        if not dest.startswith('#'): await send(c,f'401 {c.nick} {dest} :No such nick/channel'); return
        ch=find(target)
        if not ch or ch['id'] not in c.joined: await send(c,f'404 {c.nick} {dest} :Cannot send to channel'); return
        mid=await irc_post(c,ch,text)
        if mid is None: await send(c,f'404 {c.nick} {dest} :Cannot send to channel')
    else:await send(c,f'421 {target(c)} {cmd} :Unknown command')
    await register(c)
class Client:
    def __init__(self,r,w):self.r=r;self.w=w;self.nick=None;self.username=None;self.userrow=None;self.registered=False;self.joined={}
async def handle(r,w):
    c=Client(r,w);clients.add(c); parent=os.getppid()
    try:
        while True:
            if os.getppid()==1:os._exit(0)
            line=await r.readline()
            if not line:break
            q=parse_line(line.decode(errors='ignore'))
            if q:await dispatch(c,*q)
    except (ConnectionError,asyncio.CancelledError):pass
    finally:clients.discard(c);w.close()
async def main():
    asyncio.create_task(irc_tail())
    s=await asyncio.start_server(handle,HOST,PORT,reuse_address=True)
    async with s:await s.serve_forever()
asyncio.run(main())

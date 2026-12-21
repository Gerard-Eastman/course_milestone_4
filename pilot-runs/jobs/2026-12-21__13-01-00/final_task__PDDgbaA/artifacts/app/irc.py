import asyncio, os, signal, sys
sys.path.insert(0,'/app')
import core
from aiohttp import web
CLIENTS=set()
IRC_MAP={}
TAIL_WAKE=asyncio.Event()
PARENT=os.getppid()
def parse_line(line):
    line=line.rstrip('\r\n')
    if not line: return '',[]
    if line.startswith(':'):
        line=line.split(' ',1)[1] if ' ' in line else ''
    if ' :' in line:
        a,b=line.split(' :',1); parts=a.split(); parts.append(b)
    else: parts=line.split()
    return (parts[0].upper(),parts[1:]) if parts else ('',[])
def target(c): return c.nick or '*'
def prefix(c): return f'{c.nick}!{c.user}@huddle'
async def send(c,text):
    if not c.writer.is_closing(): c.writer.write((':huddle '+text+'\r\n').encode()); await c.writer.drain()
async def raw(c,text):
    if not c.writer.is_closing(): c.writer.write((text+'\r\n').encode()); await c.writer.drain()
async def numeric(c,n,rest): await send(c,f'{n} {target(c)} {rest}')
def token_user(tok):
    return core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone()
def find_channel(name):
    if not isinstance(name,str) or not name.startswith('#') or '/' not in name[1:]: return None
    slug,cn=name[1:].split('/',1)
    return core.db().execute('SELECT c.*,w.slug,w.name wname FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,cn)).fetchone()
def irc_name(ch): return '#'+ch['slug']+'/'+ch['name']
def nick_users(cid):
    return [x for x in CLIENTS if x.registered and cid in x.joined]
async def names_reply(c,ch):
    ns=' '.join(x.nick for x in nick_users(ch['id']))
    await send(c,f'353 {target(c)} = {irc_name(ch)} :{ns}')
    await send(c,f'366 {target(c)} {irc_name(ch)} :End of /NAMES list')
async def try_register(c):
    if c.registered or not c.user or not c.nick or c.account is None:
        if c.user and c.nick and c.account is None: await numeric(c,464,':Password incorrect')
        return
    c.registered=True
    await send(c,f'001 {c.nick} :Welcome to the Huddle IRC gateway {c.nick}!{c.user}@huddle')
    await send(c,f'002 {c.nick} :Your host is huddle')
    await send(c,f'003 {c.nick} :This server was created today')
    await send(c,f'004 {c.nick} huddle huddle-1.0 o nt')
    await send(c,f'005 {c.nick} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server')
    await send(c,f'422 {c.nick} :MOTD File is missing')
async def join(c,name):
    ch=find_channel(name)
    if not ch: await numeric(c,403,f'{name} :No such channel'); return
    uid=c.account['id']
    if ch['is_archived'] or ch['is_private'] or ch['is_dm'] or core.role_of(uid,ch['workspace_id'])=='guest':
        if not core.is_ch_member(uid,ch['id']): await numeric(c,403,f'{name} :No such channel'); return
    if not core.is_ch_member(uid,ch['id']):
        w=core.get_ws(ch['workspace_id'])
        if not core.role_of(uid,w['id']):
            if w['join_mode']!='open': await numeric(c,403,f'{name} :No such channel'); return
            with core.tx() as x:
                x.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
                x.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,core.now()))
                u=x.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
                core.emit(x,ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(u)})
        else:
            with core.tx() as x:
                added=x.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,core.now())).rowcount
                if added:
                    u=x.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
                    core.emit(x,ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(u)})
    c.joined[ch['id']]=name
    await raw(c,f':{prefix(c)} JOIN {name}')
    await names_reply(c,ch)

async def irc_post(channel_id,user_id,body,c):
    with core.tx() as x:
        ch=x.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        if not ch or ch['is_archived'] or not core.can_access(user_id,channel_id): return None
        row=x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(channel_id,user_id,body,None,core.now()))
        mid=row.lastrowid
        eid=core.emit(x,channel_id,'message.created',{'message':{'id':mid}})
        x.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
        core.resolve_mentions(x,body,user_id,channel_id,mid)
        mr=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        obj=core.message_obj(mr)
        frame={'type':'message.created','event_id':eid,'channel_id':channel_id,'message':obj}
        x.execute('UPDATE events SET payload=? WHERE channel_id=? AND event_id=?',(__import__('json').dumps(frame),channel_id,eid))
    IRC_MAP[mid]=(c,prefix(c))
    TAIL_WAKE.set()
    return mid

async def deliver(row):
    import json
    frame=json.loads(row['payload'])
    if frame.get('type')!='message.created': return
    msg=frame.get('message') or {}
    mid=msg.get('id')
    sender,pfx=IRC_MAP.pop(mid,(None,None))
    if not pfx:
        u=core.db().execute('SELECT username FROM users WHERE id=?',(msg.get('author_id'),)).fetchone()
        pfx=(u['username']+'!'+u['username']+'@huddle') if u else 'unknown!unknown@huddle'
    ch=core.db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(row['channel_id'],)).fetchone()
    if not ch: return
    name=irc_name(ch)
    body=msg.get('body','')
    for other in list(CLIENTS):
        if not other.registered or other is sender or ch['id'] not in other.joined: continue
        for line in body.replace('\r','').split('\n'):
            if line: await raw(other,f':{pfx} PRIVMSG {name} :{line}')

async def tail_loop():
    r=core.db().execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()
    pos=int(r['n'])
    while True:
        try:
            await asyncio.wait_for(TAIL_WAKE.wait(),timeout=.1)
        except asyncio.TimeoutError: pass
        TAIL_WAKE.clear()
        rows=core.db().execute("SELECT seq,payload,kind,channel_id FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall()
        for row in rows:
            pos=int(row['seq'])
            if row['kind']=='message.created': await deliver(row)

async def dispatch(c,cmd,args):
    if cmd=='PASS':
        if c.registered: await numeric(c,462,':You may not reregister'); return
        if not args: await numeric(c,461,'* PASS :Not enough parameters'); return
        u=token_user(args[-1])
        if not u: await send(c,'464 * :Password incorrect')
        else: c.account=u
        await try_register(c); return
    if cmd=='NICK':
        if c.registered:
            if not args: await numeric(c,431,':No nickname given'); return
            new=args[0]
            if not valid_nick(new): await numeric(c,432,f'{target(c)} {new} :Erroneous nickname'); return
            if any(x is not c and x.nick.lower()==new.lower() for x in CLIENTS): await numeric(c,433,f'{new} :Nickname is already in use'); return
            old=c.nick; c.nick=new
            c.writer.write((f':{old}!{c.user}@huddle NICK :{new}\r\n').encode()); await c.writer.drain(); return
        if not args: await numeric(c,431,':No nickname given'); return
        new=args[0]
        if not valid_nick(new): await numeric(c,432,f'{target(c)} {new} :Erroneous nickname'); return
        if any(x.nick and x.nick.lower()==new.lower() for x in CLIENTS): await numeric(c,433,f'{new} :Nickname is already in use'); return
        c.nick=new; await try_register(c); return
    if cmd=='USER':
        if c.registered: await numeric(c,462,':You may not reregister'); return
        if not args: await numeric(c,461,'* USER :Not enough parameters'); return
        c.user=args[0]; await try_register(c); return
    if cmd=='PING':
        await send(c,'PONG huddle :'+(args[-1] if args else '')); return
    if cmd=='PONG': return
    if cmd=='QUIT': raise EOFError
    if not c.registered:
        if cmd in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'): await numeric(c,451,':You have not registered')
        else: await numeric(c,421,f'{cmd} :Unknown command')
        return
    if cmd=='PRIVMSG':
        if len(args)<2:
            await numeric(c,461,'PRIVMSG :Not enough parameters'); return
        name=args[0]; text=args[1]
        if not name.startswith('#'):
            await numeric(c,401,f'{name} :No such nick/channel'); return
        ch=find_channel(name)
        if not ch or ch['id'] not in c.joined:
            await numeric(c,404,f'{name} :Cannot send to channel'); return
        if not text.strip():
            await numeric(c,412,':No text to send'); return
        mid=await irc_post(ch['id'],c.account['id'],text,c)
        if mid is None:
            await numeric(c,404,f'{name} :Cannot send to channel')
        return
    if cmd=='JOIN':
        if not args: await numeric(c,461,'JOIN :Not enough parameters'); return
        for n in args[0].split(','): await join(c,n)
    elif cmd=='NAMES':
        if not args: await send(c,f'366 {target(c)} * :End of /NAMES list'); return
        ch=find_channel(args[0])
        if ch and ch['id'] in c.joined: await names_reply(c,ch)
        else: await send(c,f'366 {target(c)} {args[0]} :End of /NAMES list')
    elif cmd=='WHO':
        await send(c,f'315 {target(c)} {args[0] if args else "*"} :End of /WHO list')
    elif cmd=='LIST':
        await send(c,f'321 {target(c)} Channel :Users Name')
        rows=core.db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.is_dm=0 ORDER BY c.id').fetchall()
        for ch in rows:
            if ch['id'] in c.joined:
                n=core.db().execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(ch['id'],)).fetchone()['n']
                await send(c,f'322 {target(c)} {irc_name(ch)} {n} :{ch["topic"] or ""}')
        await send(c,f'323 {target(c)} :End of /LIST')
    elif cmd in ('TOPIC','MODE'):
        if not args: await numeric(c,461,f'{cmd} :Not enough parameters'); return
        if cmd=='MODE' and not args[0].startswith('#'):
            await send(c,f'221 {target(c)} +i'); return
        ch=find_channel(args[0])
        if not ch or ch['id'] not in c.joined: await numeric(c,403,f'{args[0]} :No such channel'); return
        if cmd=='TOPIC':
            if ch['topic']: await send(c,f'332 {target(c)} {args[0]} :{ch["topic"]}')
            else: await send(c,f'331 {target(c)} {args[0]} :No topic is set')
        else: await send(c,f'324 {target(c)} {args[0]} +nt')
    else: await numeric(c,421,f'{cmd} :Unknown command')
def valid_nick(x):
    import re
    return bool(re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\\\^`\{\}\|]{1,30}',x))
class Conn:
    def __init__(self,r,w):
        self.reader=r; self.writer=w; self.account=None; self.nick=None; self.user=None; self.registered=False; self.joined={}
async def client(reader,writer):
    c=Conn(reader,writer); CLIENTS.add(c)
    try:
        while True:
            line=await reader.readline()
            if not line: break
            cmd,args=parse_line(line.decode(errors='replace'))
            if cmd: await dispatch(c,cmd,args)
    except (EOFError,ConnectionError,asyncio.CancelledError): pass
    finally:
        CLIENTS.discard(c); writer.close(); await writer.wait_closed()
async def parent_watch():
    while os.getppid()==PARENT: await asyncio.sleep(.1)
    os._exit(0)
async def main():
    asyncio.create_task(parent_watch())
    asyncio.create_task(tail_loop())
    server=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
    async with server: await server.serve_forever()
if __name__=='__main__': asyncio.run(main())

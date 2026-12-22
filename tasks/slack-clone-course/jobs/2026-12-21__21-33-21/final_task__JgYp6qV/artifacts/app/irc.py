import asyncio,os,sys,re
from core import db,tx,now,auth_token,get_channel,role_of,is_ch_member,emit,user_obj,head
HOST='0.0.0.0'; PORT=6667; CLIENTS=set(); START_PARENT=os.getppid()
def parse_line(line):
    line=line.rstrip('\r\n')
    if line.startswith(':') and ' ' in line: line=line.split(' ',1)[1]
    if not line: return '',[]
    parts=[]; cur=''; trailing=False
    for x in line.split(' '):
        if trailing: cur+=' '+x
        elif x.startswith(':'): cur=x[1:]; trailing=True
        elif x!='': parts.append(x)
    if trailing: parts.append(cur)
    else: parts.extend([x for x in line.split(' ')[len(parts):] if x!=''])
    return (parts[0].upper() if parts else ''),parts[1:]
def line(c,code,rest=''):
    return ':huddle '+str(code)+' '+(c.nick or '*')+' '+rest+'\r\n'
def prefix(c): return ':'+c.nick+'!'+(c.username or c.user['username'])+'@huddle'
def send(c,x): c.writer.write(x.encode())
def find_channel(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,n=name[1:].split('/',1)
    c=db(); r=c.execute('SELECT ch.* FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(slug,n)).fetchone(); c.close(); return r
async def register(c):
    if c.registered or not c.user or not c.nick or not c.username: return
    c.registered=True
    for x in [('001',':Welcome to the Huddle IRC gateway '+c.nick+'!'+c.username+'@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]: send(c,line(c,x[0],x[1]))
    await c.writer.drain()
def names(c,name):
    vals=[]
    for x in CLIENTS:
        if x is not c and x.registered and x.nick and name in x.joined: vals.append(x.nick)
    if c.nick not in vals: vals.insert(0,c.nick)
    return ' '.join(vals)
async def join(c,name):
    ch=find_channel(name)
    if not ch: send(c,line(c,403,name+' :No such channel')); return
    if ch['is_archived'] or ch['is_private'] or ch['is_dm']: send(c,line(c,403,name+' :No such channel')); return
    d=db(); w=d.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); role=role_of(d,w['id'],c.user['id'])
    if role=='guest' or (not role and w['join_mode']!='open'):
        d.close(); send(c,line(c,403,name+' :No such channel')); return
    if not is_ch_member(d,ch['id'],c.user['id']):
        with tx(d):
            if not role:
                d.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],c.user['id'],'member',now()))
            q=d.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],c.user['id'],now()))
            if q.rowcount: emit(d,ch['id'],'member.joined',{'user_id':c.user['id'],'user':user_obj(c.user)})
    d.close(); c.joined[name]=ch['id']; send(c,prefix(c)+' JOIN '+name+'\r\n'); send(c,line(c,353,'= '+name+' :'+names(c,name))); send(c,line(c,366,name+ ' :End of /NAMES list'))
async def dispatch(c,cmd,a):
    if cmd=='PASS':
        if c.registered: send(c,line(c,462,':You may not reregister')); return
        if not a: send(c,':huddle 461 * PASS :Not enough parameters\r\n'); return
        d=db(); u=auth_token(d,a[0]); d.close()
        if not u: send(c,':huddle 464 * :Password incorrect\r\n')
        else: c.user=u
    elif cmd=='NICK':
        if not a: send(c,line(c,431,':No nickname given')); return
        n=a[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}',n): send(c,line(c,432,n+' :Erroneous nickname')); return
        if any(x is not c and x.nick and x.nick.lower()==n.lower() for x in CLIENTS): send(c,line(c,433,n+' :Nickname is already in use')); return
        old=c.nick; c.nick=n
        if not c.user and c.username: send(c,line(c,464,':Password incorrect'))
        elif c.registered: send(c,':'+old+'!'+(c.username or c.user['username'])+'@huddle NICK :'+n+'\r\n')
    elif cmd=='USER':
        if c.registered: send(c,line(c,462,':You may not reregister')); return
        if not a: send(c,line(c,461,'USER :Not enough parameters')); return
        c.username=a[0]
        if not c.user and c.nick: send(c,line(c,464,':Password incorrect'))
    elif cmd in ('PING','PONG'):
        if cmd=='PING': send(c,':huddle PONG huddle :'+(a[0] if a else '')+'\r\n')
    elif cmd=='QUIT': c.close=True
    elif cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'): send(c,line(c,421,cmd+' :Unknown command')); return
    elif not c.registered: send(c,line(c,451,':You have not registered')); return
    elif cmd=='JOIN':
        if not a: send(c,line(c,461,'JOIN :Not enough parameters')); return
        for n in a[0].split(','): await join(c,n)
    elif cmd=='NAMES':
        n=a[0] if a else '*'
        if n in c.joined: send(c,line(c,353,'= '+n+' :'+names(c,n))); send(c,line(c,366,n+' :End of /NAMES list'))
        else: send(c,line(c,366,n+' :End of /NAMES list'))
    elif cmd=='WHO': send(c,line(c,315,(a[0] if a else '*')+' :End of /WHO list'))
    elif cmd=='LIST':
        send(c,line(c,321,'Channel :Users Name')); d=db()
        for r in d.execute('SELECT w.slug,ch.name,ch.topic,ch.id FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id JOIN channel_members cm ON cm.channel_id=ch.id WHERE cm.user_id=? ORDER BY ch.id',(c.user['id'],)):
            n='#'+r['slug']+'/'+r['name']; count=d.execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(r['id'],)).fetchone()['n']; send(c,line(c,322,n+' '+str(count)+' :'+(r['topic'] or '')))
        d.close(); send(c,line(c,323,':End of /LIST'))
    elif cmd in ('TOPIC','MODE'):
        if not a: send(c,line(c,461,cmd+' :Not enough parameters')); return
        if cmd=='MODE' and not a[0].startswith('#'): send(c,line(c,221,'+i')); return
        n=a[0]; cid=c.joined.get(n)
        if not cid: send(c,line(c,403,n+' :No such channel')); return
        d=db(); r=d.execute('SELECT topic FROM channels WHERE id=?',(cid,)).fetchone(); d.close()
        send(c,line(c,332,n+' :'+r['topic']) if cmd=='TOPIC' and r['topic'] else line(c,331,n+' :No topic is set') if cmd=='TOPIC' else line(c,324,n+' +nt'))
async def handle_client(reader,writer):
    c=type('Conn',(),{})(); c.reader=reader;c.writer=writer;c.user=None;c.nick=None;c.username=None;c.registered=False;c.joined={};c.close=False;CLIENTS.add(c)
    try:
        while not c.close:
            raw=await reader.readline()
            if not raw: break
            cmd,a=parse_line(raw.decode(errors='replace'))
            if cmd: await dispatch(c,cmd,a); await register(c)
    finally:
        CLIENTS.discard(c); writer.close(); await writer.wait_closed()
async def parent_watch():
    while True:
        if os.getppid()!=START_PARENT: os._exit(0)
        await asyncio.sleep(.1)
async def main():
    asyncio.create_task(parent_watch())
    s=await asyncio.start_server(handle_client,HOST,PORT,reuse_address=True)
    async with s: await s.serve_forever()
BRIDGE_WAKE=asyncio.Event()
IRC_SENT={}
IRC_POS=0

def irc_name(cid):
    c=db()
    r=c.execute('SELECT w.slug,ch.name FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ch.id=?',(cid,)).fetchone()
    c.close()
    return '#'+r['slug']+'/'+r['name'] if r else None

def irc_post(cid,uid,body):
    c=db()
    try:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch or ch['is_archived'] or not __import__('core').can_access(c,ch,uid): return None
        t=now()
        with tx(c):
            mid=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(cid,uid,body,None,t)).lastrowid
            mentions=__import__('core').resolve_mentions(c,body,cid,uid)
            for x in mentions: c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,x))
            eid=head(c,cid)+1
            c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
            r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
            mo=__import__('core').message_obj(c,r); mo.pop('event_id',None)
            emit(c,cid,'message.created',{'message':mo})
        return mid
    finally: c.close()

def bridge_deliver(row):
    try:
        frame=__import__('json').loads(row['payload'])
        if frame.get('type')!='message.created': return
        m=frame.get('message') or {}; mid=m.get('id'); cid=row['channel_id']
        item=IRC_SENT.pop(mid,None)
        if item:
            sender,prefix=item
        else:
            sender=None
            c=db(); u=c.execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone(); c.close()
            prefix=(u['username'] if u else 'user')+'!'+(u['username'] if u else 'user')+'@huddle'
        name=irc_name(cid)
        if not name: return
        body=m.get('body','')
        for conn in list(CLIENTS):
            if not conn.registered or name not in conn.joined or conn is sender: continue
            for part in body.split('\n'):
                part=part.replace('\r','')
                if part: send(conn,':'+prefix+' PRIVMSG '+name+' :'+part+'\r\n')
    except Exception: pass

async def bridge_tail():
    global IRC_POS
    c=db()
    IRC_POS=c.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    c.close()
    while True:
        try:
            try: await asyncio.wait_for(BRIDGE_WAKE.wait(),.1)
            except asyncio.TimeoutError: pass
            BRIDGE_WAKE.clear()
            c=db()
            rows=c.execute('SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq LIMIT 1000',(IRC_POS,)).fetchall()
            c.close()
            for row in rows:
                IRC_POS=row['seq']; bridge_deliver(row)
        except Exception:
            await asyncio.sleep(.1)

_old_dispatch=dispatch
async def dispatch(c,cmd,a):
    if cmd=='PRIVMSG' and not c.registered:
        await _old_dispatch(c,cmd,a)
        return
    if cmd=='PRIVMSG':
        if len(a)<2: send(c,line(c,461,'PRIVMSG :Not enough parameters')); return
        target,text=a[0],a[1]
        if not target.startswith('#'): send(c,line(c,401,target+' :No such nick/channel')); return
        if not text.strip(): send(c,line(c,412,':No text to send')); return
        cid=c.joined.get(target)
        if cid is None: send(c,line(c,404,target+' :Cannot send to channel')); return
        mid=irc_post(cid,c.user['id'],text)
        if mid is None: send(c,line(c,404,target+' :Cannot send to channel')); return
        IRC_SENT[mid]=(c,c.nick+'!'+(c.username or c.user['username'])+'@huddle')
        BRIDGE_WAKE.set()
        return
    await _old_dispatch(c,cmd,a)

async def _bridge_main():
    global START_PARENT
    asyncio.create_task(parent_watch())
    asyncio.create_task(bridge_tail())
    s=await asyncio.start_server(handle_client,HOST,PORT,reuse_address=True)
    async with s: await s.serve_forever()

if __name__=='__main__': asyncio.run(_bridge_main())

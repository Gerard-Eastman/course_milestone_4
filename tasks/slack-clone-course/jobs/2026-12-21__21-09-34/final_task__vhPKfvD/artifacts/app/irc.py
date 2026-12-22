import asyncio, os, re, json, core
HOST='0.0.0.0'; PORT=6667
CONNS=[]; PARENT=os.getppid()
IRC_WAKE=asyncio.Event()
IRC_SENT={}
def parse_line(line):
    line=line.rstrip("\r\n")
    if not line:return None,[]
    if line.startswith(":"):
        if " " not in line:return None,[]
        line=line.split(" ",1)[1]
    if " " in line:
        cmd,rest=line.split(" ",1)
    else:
        cmd,rest=line,""
    parts=[]
    while rest:
        rest=rest.lstrip(" ")
        if not rest:break
        if rest.startswith(":"):
            parts.append(rest[1:])
            break
        if " " in rest:
            item,rest=rest.split(" ",1);parts.append(item)
        else:
            parts.append(rest);break
    return cmd.upper(),parts

def prefix(c): return (c.get('nick') or '*')+'!'+(c.get('username') or 'user')+'@huddle'
async def send(w,code,target,rest):
    w.write((':huddle '+code+' '+target+' '+rest+'\r\n').encode()); await w.drain()
async def numeric(w,code,c,rest): await send(w,code,c.get('nick') or '*',rest)
def find_channel(name):
    if not isinstance(name,str) or not name.startswith('#') or '/' not in name[1:]:return None
    slug,n=name[1:].split('/',1)
    return core.db().execute('select c.*,w.slug,w.name wname,w.join_mode from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and c.is_dm=0',(slug,n)).fetchone()
def channel_name(r):return '#'+r['slug']+'/'+r['name']
def irc_post(channel_id,user_id,body):
    c=core.db().execute('select * from channels where id=?',(channel_id,)).fetchone()
    if not c or c['is_archived'] or not core.can_access(user_id,channel_id):return None
    with core.tx() as x:
        c=x.execute('select * from channels where id=?',(channel_id,)).fetchone()
        if not c or c['is_archived'] or not core.can_access(user_id,channel_id):return None
        mid=x.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(channel_id,user_id,body,None,core.now())).lastrowid
        for uid in core.resolve_mentions(body,user_id,c['workspace_id'],channel_id):
            x.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,uid))
        m=core.message_obj(core.db().execute('select * from messages where id=?',(mid,)).fetchone())
        eid=core.emit(x,channel_id,'message.created',{'message':m})
        x.execute('update messages set event_id=? where id=?',(eid,mid))
    return mid
async def deliver(row):
    try: frame=json.loads(row['payload'])
    except: return
    if frame.get('type')!='message.created':return
    msg=frame.get('message') or {}; mid=msg.get('id')
    sender,pre=IRC_SENT.pop(mid,(None,None))
    if not pre:
        au=core.db().execute('select username from users where id=?',(msg.get('author_id'),)).fetchone()
        pre=(au['username']+'!'+au['username']+'@huddle') if au else 'user!user@huddle'
    r=core.db().execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(row['channel_id'],)).fetchone()
    if not r:return
    name=channel_name(r)
    for other in list(CONNS):
        if not other.get('registered') or other is sender or r['id'] not in other.get('joined',{}):continue
        body=msg.get('body','')
        for line in body.split('\n'):
            line=line.replace('\\r','')
            if not line:continue
            try:
                other['_writer'].write((':'+pre+' PRIVMSG '+name+' :'+line+'\\r\\n').encode())
                await other['_writer'].drain()
            except:pass
async def irc_tail():
    pos=core.db().execute('select coalesce(max(seq),0) n from events').fetchone()['n']
    while True:
        try:
            try: await asyncio.wait_for(IRC_WAKE.wait(),.1)
            except asyncio.TimeoutError: pass
            IRC_WAKE.clear()
            rows=list(core.db().execute("select seq,channel_id,event_id,payload from events where seq>? order by seq",(pos,)))
            for row in rows:
                pos=row['seq']
                await deliver(row)
        except Exception as e:
            import traceback; traceback.print_exc()
            await asyncio.sleep(.1)
def nicks(r):
    out=[]
    for c in CONNS:
        if r['id'] in c.get('joined',{}) and c.get('registered'):out.append(c['nick'])
    return ' '.join(out)
async def register(c,w):
    if c.get('registered'):return
    if c.get('nick') and c.get('username') and not c.get('userrow'):
        await numeric(w,'464',c,':Password incorrect')
        return
    if not (c.get('userrow') and c.get('nick') and c.get('username')):return
    c['registered']=True;n=c['nick']
    for code,rest in [('001',':Welcome to the Huddle IRC gateway '+n+'!'+c['username']+'@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]:await numeric(w,code,c,rest)
async def join(c,w,name):
    r=find_channel(name)
    if not r: await numeric(w,'403',c,name+' :No such channel');return
    uid=c['userrow']['id']; member=core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(r['id'],uid)).fetchone()
    allowed=False
    if member:allowed=True
    elif r['is_archived'] or r['is_private']:allowed=False
    else:
        role=core.role_of(uid,r['workspace_id'])
        if role in ('owner','admin','member') or (not role and r['join_mode']=='open'):allowed=True
    if not allowed:await numeric(w,'403',c,name+' :No such channel');return
    if not member:
        with core.tx() as x:
            if not core.role_of(uid,r['workspace_id']):
                x.execute('insert or ignore into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(r['workspace_id'],uid,'member',core.now()))
            x.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(r['id'],uid,core.now()))
            u=core.db().execute('select * from users where id=?',(uid,)).fetchone()
            if x.execute('select changes()').fetchone()[0]:core.emit(x,r['id'],'member.joined',{'user_id':uid,'user':core.user_obj(u)})
    c.setdefault('joined',{})[r['id']]=name
    w.write((':'+prefix(c)+' JOIN '+name+'\r\n').encode())
    await numeric(w,'353',c,'= '+name+' :'+nicks(r));await numeric(w,'366',c,name+ ' :End of /NAMES list')
async def dispatch(c,w,cmd,args):
    n=c.get('nick') or '*'
    if cmd=='PASS':
        if c.get('registered'):await numeric(w,'462',c,':You may not reregister');return
        if not args:await send(w,'461','*','PASS :Not enough parameters');return
        r=core.db().execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(args[0],)).fetchone()
        if not r:await send(w,'464','*',':Password incorrect');return
        c['userrow']=r;await register(c,w);return
    if cmd=='NICK':
        if not args:await send(w,'431',n,':No nickname given');return
        nick=args[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`\{\}\|]{1,30}',nick):await send(w,'432',n,nick+' :Erroneous nickname');return
        if any(x is not c and x.get('nick','').lower()==nick.lower() for x in CONNS):await send(w,'433',n,nick+' :Nickname is already in use');return
        old=c.get('nick');c['nick']=nick
        if c.get('registered') and old:w.write((':'+prefix(dict(c,nick=old))+' NICK :'+nick+'\r\n').encode())
        await register(c,w);return
    if cmd=='USER':
        if c.get('registered'):await numeric(w,'462',c,':You may not reregister');return
        if not args:await send(w,'461',n,'USER :Not enough parameters');return
        c['username']=args[0];await register(c,w);return
    if cmd=='PING':
        w.write((':huddle PONG huddle :'+(args[0] if args else '')+'\r\n').encode());await w.drain();return
    if cmd in ('PONG',):return
    if cmd=='QUIT':return 'quit'
    if cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):
        await numeric(w,'421',c,cmd+' :Unknown command');return
    if not c.get('registered'):await numeric(w,'451',c,':You have not registered');return
    if cmd=='PRIVMSG':
        if len(args)<2:await numeric(w,'461',c,'PRIVMSG :Not enough parameters');return
        target,text=args[0],args[1]
        if not target.startswith('#'):await numeric(w,'401',c,target+' :No such nick/channel');return
        r=find_channel(target)
        if not r or r['id'] not in c.get('joined',{}):await numeric(w,'404',c,target+' :Cannot send to channel');return
        if not text.strip():await numeric(w,'412',c,':No text to send');return
        mid=irc_post(r['id'],c['userrow']['id'],text)
        if mid is None:await numeric(w,'404',c,target+' :Cannot send to channel');return
        IRC_SENT[mid]=(c,prefix(c));IRC_WAKE.set();return
    if cmd=='JOIN':
        if not args:await numeric(w,'461',c,'JOIN :Not enough parameters');return
        for name in args[0].split(','):await join(c,w,name)
    elif cmd=='NAMES':
        if not args:await numeric(w,'366',c,'* :End of /NAMES list');return
        r=find_channel(args[0])
        if r and r['id'] in c.get('joined',{}):await numeric(w,'353',c,'= '+args[0]+' :'+nicks(r));await numeric(w,'366',c,args[0]+' :End of /NAMES list')
        else:await numeric(w,'366',c,args[0]+' :End of /NAMES list')
    elif cmd=='WHO':await numeric(w,'315',c,(args[0] if args else '*')+' :End of /WHO list')
    elif cmd=='LIST':
        await numeric(w,'321',c,'Channel :Users Name')
        for r in core.db().execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id join channel_members cm on cm.channel_id=c.id where cm.user_id=? and c.is_dm=0 order by c.id',(c['userrow']['id'],)):
            cnt=core.db().execute('select count(*) from channel_members where channel_id=?',(r['id'],)).fetchone()[0]
            await numeric(w,'322',c,channel_name(r)+' '+str(cnt)+' :'+(r['topic'] or ''))
        await numeric(w,'323',c,':End of /LIST')
    elif cmd in ('TOPIC','MODE'):
        name=args[0] if args else None
        if not name:await numeric(w,'461',c,cmd+' :Not enough parameters');return
        if cmd=='MODE' and not name.startswith('#'):await numeric(w,'221',c,'+i');return
        r=find_channel(name)
        if not r or r['id'] not in c.get('joined',{}):await numeric(w,'403',c,name+' :No such channel');return
        if cmd=='MODE':await numeric(w,'324',c,name+' +nt')
        elif r['topic']:await numeric(w,'332',c,name+' :'+r['topic'])
        else:await numeric(w,'331',c,name+' :No topic is set')
async def handle_client(r,w):
    c={'nick':None,'username':None,'userrow':None,'registered':False,'joined':{},'_writer':w}
    CONNS.append(c)
    try:
        while True:
            line=await r.readline()
            if not line:break
            raw=line.decode(errors='replace').rstrip('\r\n')
            if raw.upper().startswith('PING '):
                token=raw[5:]
                if token.startswith(':'): token=token[1:]
                w.write((':huddle PONG huddle :'+token+'\r\n').encode())
                await w.drain()
                continue
            parsed=parse_line(raw)
            if not parsed:continue
            z=await dispatch(c,w,*parsed)
            if z=='quit':break
    finally:
        try:
            CONNS.remove(c)
        except ValueError:
            pass
        w.close()
        await w.wait_closed()
async def watch():
    while True:
        if os.getppid()!=PARENT:os._exit(0)
        await asyncio.sleep(.1)
async def main():
    server=await asyncio.start_server(handle_client,HOST,PORT,reuse_address=True)
    asyncio.create_task(watch())
    asyncio.create_task(irc_tail())
    async with server:await server.serve_forever()
if __name__=='__main__':asyncio.run(main())

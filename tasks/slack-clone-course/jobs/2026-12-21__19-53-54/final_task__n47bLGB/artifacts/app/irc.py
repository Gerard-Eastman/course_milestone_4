import asyncio,os,re,core,json
CONNS=[];PARENT=os.getppid();PREFIXES={};USER_PREFIXES={};ORIGINS={}
def parse_line(raw):
    s=raw.decode(errors='ignore').rstrip('\r\n')
    if not s:return None,[]
    if s.startswith(':') and ' ' in s:s=s.split(' ',1)[1]
    if ' :' in s:
        a,b=s.split(' :',1);return a.split(),[b]
    p=s.split();return p,[]
def target(c):return c['nick'] or '*'
async def send(c,code,rest):
    c['w'].write((':huddle '+str(code)+' '+target(c)+' '+rest+'\r\n').encode())
    await c['w'].drain()
async def line(c,x):
    c['w'].write((x+'\r\n').encode());await c['w'].drain()
def validnick(x):return bool(re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}',x or ''))
def channel(name):
    if not name.startswith('#') or name.count('/')!=1:return None
    slug,n=name[1:].split('/',1)
    return core.db().execute('SELECT c.*,w.slug,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,n)).fetchone()
async def reg(c):
    if c['user'] and c['nick'] and c['uname'] and c['pass'] and not c['registered']:
        c['registered']=True
        USER_PREFIXES[c['user']['id']]=(c['nick'],c['uname'])
        async def x():
            n=c['nick'];u=c['uname']
            await line(c,':huddle 001 '+n+' :Welcome to the Huddle IRC gateway '+n+'!'+u+'@huddle')
            await line(c,':huddle 002 '+n+' :Your host is huddle')
            await line(c,':huddle 003 '+n+' :This server was created today')
            await line(c,':huddle 004 '+n+' huddle huddle-1.0 o nt')
            await line(c,':huddle 005 '+n+' CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server')
            await line(c,':huddle 422 '+n+' :MOTD File is missing')
        await x()
    return None
async def names(c,ch):
    ns=[]
    for q in CONNS:
        if ch['id'] in q['joined'] and q['registered']:ns.append(q['nick'])
    await send(c,353,'= '+c['joined'][ch['id']]+' :'+(' '.join(ns)))
    await send(c,366,c['joined'][ch['id']]+' :End of /NAMES list')
async def dispatch(c,p,trail):
    if not p:return
    cmd=p[0].upper();a=p[1:]
    known={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
    if cmd not in known:return await send(c,421,cmd+' :Unknown command')
    if cmd=='QUIT':c['quit']=True;return
    if cmd=='PING':return await line(c,':huddle PONG huddle :'+(trail[0] if trail else (a[0] if a else '')))
    if cmd=='PONG':return
    if cmd=='PASS':
        if c['registered']:return await send(c,462,':You may not reregister')
        if not a:return await send(c,461,'PASS :Not enough parameters')
        q=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(a[0],)).fetchone()
        if not q:return await send(c,464,'* :Password incorrect')
        c['user']=q;c['pass']=True;return await reg(c)
    if cmd=='NICK':
        if c['registered']:
            if not a:return await send(c,431,':No nickname given')
            if not validnick(a[0]):return await send(c,432,a[0]+' :Erroneous nickname')
            if any(x is not c and x['nick'] and x['nick'].lower()==a[0].lower() for x in CONNS):return await send(c,433,a[0]+' :Nickname is already in use')
            old=c['nick'];c['nick']=a[0];return await line(c,':'+old+'!'+c['uname']+'@huddle NICK :'+a[0])
        if not a:return await send(c,431,'* :No nickname given')
        if not validnick(a[0]):return await send(c,432,'* '+a[0]+' :Erroneous nickname')
        if any(x is not c and x['nick'] and x['nick'].lower()==a[0].lower() for x in CONNS):return await send(c,433,a[0]+' :Nickname is already in use')
        c['nick']=a[0]
        if c['user'] is None and c['uname'] is not None:return await send(c,464,c['nick']+' :Password incorrect')
        return await reg(c)
    if cmd=='USER':
        if c['registered']:return await send(c,462,':You may not reregister')
        if not a:return await send(c,461,'USER :Not enough parameters')
        c['uname']=a[0]
        if c['user'] is None and c['nick']:return await send(c,464,c['nick']+' :Password incorrect')
        return await reg(c)
    if not c['registered']:return await send(c,451,':You have not registered')
    if cmd in ('JOIN','TOPIC','MODE') and not a:
        return await send(c,461,cmd+' :Not enough parameters')
    if cmd=='JOIN':
        for nm in a[0].split(','):
            ch=channel(nm)
            if not ch or ch['is_archived'] or ch['is_private'] or ch['is_dm'] or (ch['join_mode']=='invite_only' and not core.role_of(c['user']['id'],ch['workspace_id'])) or core.role_of(c['user']['id'],ch['workspace_id'])=='guest':
                await send(c,403,nm+' :No such channel');continue
            if not core.is_ch_member(c['user']['id'],ch['id']):
                with core.tx() as x:
                    if not core.role_of(c['user']['id'],ch['workspace_id']):x.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(ch['workspace_id'],c['user']['id'],'member',core.now()))
                    x.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],c['user']['id'],core.now()))
                    core.emit(x,ch['id'],'member.joined',{'user_id':c['user']['id'],'user':core.user_obj(c['user'])})
            c['joined'][ch['id']]=nm;await line(c,':'+c['nick']+'!'+c['uname']+'@huddle JOIN '+nm);await names(c,ch)
        return
    if cmd=='NAMES':
        if not a:return await send(c,366,'* :End of /NAMES list')
        ch=channel(a[0])
        if ch and ch['id'] in c['joined']:return await names(c,ch)
        return await send(c,366,a[0]+' :End of /NAMES list')
    if cmd=='WHO':return await send(c,315,a[0]+' :End of /WHO list')
    if cmd=='MODE':
        if a[0].startswith('#'):
            ch=channel(a[0])
            if ch and ch['id'] in c['joined']:return await send(c,324,a[0]+' +nt')
            return await send(c,403,a[0]+' :No such channel')
        return await send(c,221,'+i')
    if cmd=='TOPIC':
        ch=channel(a[0])
        if not ch or ch['id'] not in c['joined']:return await send(c,403,a[0]+' :No such channel')
        return await send(c,332,a[0]+' :'+(ch['topic'] or '')) if ch['topic'] else await send(c,331,a[0]+' :No topic is set')
    if cmd=='LIST':
        await send(c,321,'Channel :Users Name')
        for ch in core.db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id ORDER BY c.id'):
            if ch['id'] in c['joined']:await send(c,322,'#'+ch['slug']+'/'+ch['name']+' 1 :'+(ch['topic'] or ''))
        return await send(c,323,':End of /LIST')
    if cmd=='PRIVMSG':
        if len(a)<1 or not trail:
            return await send(c,461,'PRIVMSG :Not enough parameters')
        dest=a[0]
        if not trail or not trail[0].strip(): return await send(c,412,':No text to send')
        ch=channel(dest)
        if not dest.startswith('#'): return await send(c,401,dest+' :No such nick')
        if ch is None: return await send(c,404,dest+' :No such channel')
        if ch['is_archived']: return await send(c,404,dest+' :Cannot send to channel')
        if ch['id'] not in c['joined']: return await send(c,404,dest+' :Cannot send to channel')
        body=trail[0]
        with core.tx() as x:
            cur=x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(ch['id'],c['user']['id'],body,None,core.now()))
            mid=cur.lastrowid
            row=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
            for mention in core.resolve_mentions(body,c['user']['id'],ch['workspace_id'],ch['id']):
                x.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,mention))
            row=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
            core.emit(x,ch['id'],'message.created',{'message':core.message_obj(row)})
            PREFIXES[mid]=(c['nick'],c['uname'],c['user']['id']); USER_PREFIXES[c['user']['id']]=(c['nick'],c['uname']); ORIGINS[mid]=c
        return

async def event_bridge():
    pos=core.db().execute('SELECT COALESCE(MAX(seq),0) x FROM events').fetchone()['x']
    while True:
        try:
            rows=core.db().execute('SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            for row in rows:
                pos=row['seq']
                f=json.loads(row['payload'])
                if f.get('type')!='message.created': continue
                m=f.get('message') or {}; a=m.get('author') or {}
                pref=USER_PREFIXES.get(m.get('author_id')); nick,ident=(pref if pref else (a.get('username','user'),a.get('username','user'))); body=m.get('body','')
                for c in list(CONNS):
                    if c is ORIGINS.get(m.get('id')): continue
                    if c.get('registered') and row['channel_id'] in c.get('joined',{}):
                        ch=c['joined'][row['channel_id']]
                        for part in body.split('\n'):
                            if part=='': continue
                            c['w'].write((':'+nick+'!'+ident+'@huddle PRIVMSG '+ch+' :'+part+'\r\n').encode())
                            await c['w'].drain()
        except Exception:
            pass
        await asyncio.sleep(.1)
async def client(r,w):
    c={'r':r,'w':w,'user':None,'nick':None,'uname':None,'pass':False,'registered':False,'joined':{},'quit':False};CONNS.append(c)
    try:
        while not c['quit']:
            raw=await r.readline()
            if not raw:break
            p,t=parse_line(raw);await dispatch(c,p,t)
    finally:CONNS[:]=[x for x in CONNS if x is not c];w.close();await w.wait_closed()
async def main():
    asyncio.create_task(event_bridge())
    s=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
    async with s:await s.serve_forever()
asyncio.run(main())

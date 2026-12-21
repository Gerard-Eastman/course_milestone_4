import asyncio, sqlite3, json, re, os
CLIENTS=set(); INFO={}
VALID_COMMANDS={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
def conn(): c=sqlite3.connect('/app/data/huddle.db'); c.row_factory=sqlite3.Row; return c
def line(cmd,target,*parts): return ':huddle '+cmd+' '+target+(' '+' '.join(parts) if parts else '')+'\r\n'
def prefix(i): return ':'+i['nick']+'!'+i['user']+'@huddle'
def parse(raw):
    x=raw.decode(errors='replace').rstrip('\r\n')
    if not x:return None,[]
    if x.startswith(':'):
        x=x.split(' ',1)[1] if ' ' in x else ''
    if not x:return None,[]
    a=x.split(' '); cmd=a.pop(0).upper(); out=[]; i=0
    while i<len(a):
        if a[i].startswith(':'): out.append(' '.join(a[i:])[1:]); break
        if a[i]!='':out.append(a[i])
        i+=1
    return cmd,out
async def send(w,x): w.write(x.encode()); await w.drain()
def target(i): return i['nick'] if i['nick'] else '*'
async def redis_client(r,w):
    try:
        while await r.read(4096):
            w.write(b'+PONG\r\n'); await w.drain()
    finally:w.close()
def token_user(tok):
    c=conn(); r=c.execute('SELECT u.id,u.username FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone(); c.close(); return dict(r) if r else None
def find(name):
    if not name.startswith('#') or '/' not in name:return None
    x=name[1:].split('/',1); c=conn(); r=c.execute('SELECT c.*,w.slug,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(x[0],x[1])).fetchone();c.close();return r
def nicknames(cid):
    return ' '.join(x['nick'] for x in INFO.values() if cid in x['joined'] and x['nick'])
async def irc_client(r,w):
    i={'nick':None,'user':None,'account':None,'registered':False,'joined':set()}; CLIENTS.add(w); INFO[w]=i
    async def register():
        if not i['registered'] and i['account'] and i['nick'] and i['user']:
            i['registered']=True; n=i['nick']
            for z in [('001',':Welcome to the Huddle IRC gateway '+n+'!'+i['user']+'@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]: await send(w,line(z[0],n,z[1]))
    async def push():
        last={}
        while True:
            await asyncio.sleep(.1)
            if not i['registered']:continue
            c=conn()
            try:
                for cid,name in list(i['joined']):
                    old=last.get(cid,0); rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,old)).fetchall()
                    for z in rows:
                        last[cid]=int(z['event_id'])
                        try:
                            p=json.loads(z['payload'])
                            if p.get('type') in ('message.created','message.reply'):
                                m=p.get('message') or {}; a=m.get('author') or {}; nick=a.get('username') or 'web'
                                body=str(m.get('body') or '').replace('\\r',' ').replace('\\n',' ')
                                await send(w,':'+nick+'!'+nick+'@huddle PRIVMSG '+name+' :'+body+'\\r\\n')
                        except Exception:
                            continue
            finally:c.close()
    task=asyncio.create_task(push())
    try:
        while True:
            raw=await r.readline()
            if not raw:break
            cmd,a=parse(raw)
            if not cmd:continue
            t=target(i)
            if cmd not in VALID_COMMANDS:
                await send(w,line('421',t,cmd,':Unknown command'))
                continue
            if cmd=='PASS':
                if i['registered']: await send(w,line('462',i['nick'],':You may not reregister'));continue
                if not a: await send(w,line('461',t,'PASS',':Not enough parameters'));continue
                u=token_user(a[0])
                if not u: await send(w,line('464',t,':Password incorrect'))
                else:i['account']=u
                await register();continue
            if cmd=='NICK':
                if i['registered'] and not a:continue
                if not a: await send(w,line('431',t,':No nickname given'));continue
                n=a[0]
                if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\^{}|`]{1,30}',n): await send(w,line('432',t,n,':Erroneous nickname'));continue
                if any(x is not w and z['nick'] and z['nick'].lower()==n.lower() for x,z in INFO.items()): await send(w,line('433',t,n,':Nickname is already in use'));continue
                old=i['nick'];i['nick']=n
                if i['registered']:await send(w,prefix(i)+' NICK :'+n)
                await register();continue
            if cmd=='USER':
                if i['registered']:await send(w,line('462',i['nick'],':You may not reregister'));continue
                if not a:await send(w,line('461',t,'USER',':Not enough parameters'));continue
                i['user']=a[0]
                if not i['account'] and i['nick']:await send(w,line('464',i['nick'],':Password incorrect'))
                await register();continue
            if cmd=='PING':
                tok=' '.join(a) if a else ''
                await send(w,':huddle PONG huddle :'+tok)
                continue
            if cmd=='PONG':continue
            if cmd=='QUIT':break
            if not i['registered']:
                if cmd in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):await send(w,line('451',t,':You have not registered'))
                continue
            if cmd in ('JOIN','TOPIC','MODE') and not a:await send(w,line('461',t,cmd,':Not enough parameters'));continue
            if cmd=='JOIN':
                for name in a[0].split(','):
                    ch=find(name); allowed=False
                    if ch:
                        c=conn(); mem=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],i['account']['id'])).fetchone(); role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],i['account']['id'])).fetchone()
                        allowed=bool(mem or (not ch['is_private'] and not ch['is_archived'] and role and role['role']!='guest' and ch['join_mode']=='open'))
                        if allowed and not mem:
                            c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,datetime(\"now\"))',(ch['workspace_id'],i['account']['id'],'member'));c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,datetime(\"now\"))',(ch['id'],i['account']['id']));c.commit()
                        c.close()
                    if not allowed:await send(w,line('403',i['nick'],name,':No such channel'));continue
                    i['joined'].add((ch['id'],name));await send(w,prefix(i)+' JOIN '+name+'\r\n');await send(w,line('353',i['nick'],'=',name,':'+nicknames(ch['id'])));await send(w,line('366',i['nick'],name,':End of NAMES list'))
            elif cmd=='NAMES':
                if not a:await send(w,line('366',i['nick'],'*',':End of NAMES list'));continue
                ch=find(a[0])
                if not ch or (ch['id'],a[0]) not in i['joined']:await send(w,line('366',i['nick'],a[0],':End of NAMES list'))
                else:await send(w,line('353',i['nick'],'=',a[0],':'+nicknames(ch['id'])));await send(w,line('366',i['nick'],a[0],':End of NAMES list'))
            elif cmd=='WHO':await send(w,line('315',i['nick'],a[0] if a else '*',':End of /WHO list'))
            elif cmd=='MODE':
                await send(w,line('221',i['nick'],'+i') if not a[0].startswith('#') else line('324',i['nick'],a[0],'+nt'))
            elif cmd=='TOPIC':
                ch=find(a[0])
                if not ch or (ch['id'],a[0]) not in i['joined']:await send(w,line('403',i['nick'],a[0],':No such channel'))
                else: await send(w,line('332',i['nick'],a[0],':'+ch['topic']) if ch['topic'] else line('331',i['nick'],a[0],':No topic is set'))
            elif cmd=='LIST':
                await send(w,line('321',i['nick'],'Channel',':Users Name'))
                c=conn()
                for ch in c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.is_dm=0 ORDER BY c.id'):
                    if (ch['id'], '#'+ch['slug']+'/'+ch['name']) in i['joined']: await send(w,line('322',i['nick'],'#'+ch['slug']+'/'+ch['name'],'1',':'+ch['topic']))
                c.close();await send(w,line('323',i['nick'],':End of /LIST'))
            elif cmd=='PRIVMSG':
                if len(a)<2 or not a[0].startswith('#'):await send(w,line('401',i['nick'],a[0] if a else '*',':No such nick/channel'));continue
                ch=find(a[0])
                if not ch or (ch['id'],a[0]) not in i['joined']:await send(w,line('403',i['nick'],a[0],':No such channel'));continue
                body=a[1];c=conn();c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,datetime(\"now\"))',(ch['id'],i['account']['id'],body));c.commit();c.close()
    finally:
        task.cancel();CLIENTS.discard(w);INFO.pop(w,None);w.close()
async def main():
    await asyncio.gather(asyncio.start_server(redis_client,'127.0.0.1',6379,reuse_address=True),asyncio.start_server(irc_client,'0.0.0.0',6667,reuse_address=True),asyncio.Event().wait())
if __name__=='__main__':asyncio.run(main())

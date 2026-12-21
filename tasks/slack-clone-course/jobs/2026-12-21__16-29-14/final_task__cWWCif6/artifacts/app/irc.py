import asyncio, os, re, sys
import core
CONNS=[]
IRC_PREFIX={}
IRC_ORIGIN={}
def line(code,target,rest): return f':huddle {code} {target} {rest}\r\n'
def parse_line(raw):
    s=raw.decode(errors='replace').strip('\r\n')
    if s.startswith(':') and ' ' in s: s=s.split(' ',1)[1]
    if not s: return '',[]
    p=s.split(' ',1); cmd=p[0].upper(); rest=p[1] if len(p)>1 else ''
    out=[]
    while rest:
        if rest.startswith(':'): out.append(rest[1:]); break
        if ' ' in rest: a,rest=rest.split(' ',1); rest=rest.lstrip()
        else: a,rest=rest,''
        if a: out.append(a)
    return cmd,out
def chan(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,n=name[1:].split('/',1)
    return core.db().execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,n)).fetchone()
async def send(st,x):
    st['w'].write(x.encode()); await st['w'].drain()
async def register(st):
    if st['registered'] or not (st['nick'] and st['username']): return
    if not st['user']:
        await send(st,line('464',st['nick'],':Password incorrect')); return
    st['registered']=True; n=st['nick']; u=st['username']
    for x in [('001',f':Welcome to the Huddle IRC gateway {n}!{u}@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]: await send(st,line(x[0],n,x[1]))
async def names(st,name):
    c=chan(name); n=st['nick']
    if not c or not core.is_ch_member(st['user']['id'],c['id']): await send(st,line('366',n,f'{name} :End of /NAMES list')); return
    vals=[]
    for q in CONNS:
        if q.get('registered') and c['id'] in q.get('joined',{}): vals.append(q['nick'])
    await send(st,line('353',n,f'= {name} :{" ".join(vals)}')); await send(st,line('366',n,f'{name} :End of /NAMES list'))
async def event_poller():
    pos=core.db().execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        rows=core.db().execute('SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
        for e in rows:
            pos=e['seq']
            try: frame=__import__('json').loads(e['payload'])
            except Exception: continue
            if frame.get('type')!='message.created': continue
            m=frame.get('message') or {}
            c=core.db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(e['channel_id'],)).fetchone()
            if not c: continue
            name='#'+c['slug']+'/'+c['name']
            author=core.db().execute('SELECT * FROM users WHERE id=?',(m.get('author_id'),)).fetchone()
            ident=IRC_PREFIX.get(m.get('id'))
            if ident:
                nick,user=ident
            else:
                nick=author['username'] if author else 'huddle'; user=nick
            for q in list(CONNS):
                if q.get('registered') and e['channel_id'] in q.get('joined',{}) and q is not IRC_ORIGIN.get(m.get('id')):
                    try:
                        for part in str(m.get('body','')).splitlines():
                            if part:
                                await send(q,f':{nick}!{user}@huddle PRIVMSG {name} :{part}\r\n')
                    except Exception:
                        if q in CONNS: CONNS.remove(q)
        await asyncio.sleep(.05)
async def handle(reader,w):
    st={'r':reader,'w':w,'user':None,'nick':None,'username':None,'registered':False,'joined':{}}
    CONNS.append(st)
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            cmd,a=parse_line(raw); n=st['nick'] or '*'
            if cmd=='PASS':
                if st['registered']: await send(st,line('462',n,':You may not reregister')); continue
                if not a: await send(st,line('461','*','PASS :Not enough parameters')); continue
                t=a[0].removeprefix('Bearer '); st['user']=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
                if not st['user']: await send(st,line('464','*',':Password incorrect'))
                else: await register(st)
            elif cmd=='NICK':
                if not a: await send(st,line('431',n,':No nickname given')); continue
                nn=a[0]
                if not (1 <= len(nn) <= 30 and all(ch.isalnum() or ch in "_-[]\\^{}|`" for ch in nn)): await send(st,line("432",n,f"{nn} :Erroneous nickname")); continue
                if any(q is not st and q.get('nick','').lower()==nn.lower() for q in CONNS): await send(st,line('433',n,f'{nn} :Nickname is already in use')); continue
                old=st['nick']; st['nick']=nn
                if st['registered'] and old: await send(st,f':{old}!{st["username"]}@huddle NICK :{nn}\r\n')
                else: await register(st)
            elif cmd=='USER':
                if st['registered']: await send(st,line('462',n,':You may not reregister')); continue
                if not a: await send(st,line('461',n,'USER :Not enough parameters')); continue
                st['username']=a[0]; await register(st)
            elif cmd=='PING':
                await send(st,':huddle PONG huddle :'+(a[0] if a else '')+'\r\n')
            elif cmd=='PONG': pass
            elif cmd=='QUIT': break
            elif cmd not in ('JOIN','NAMES','WHO','LIST','TOPIC','MODE','PRIVMSG'):
                await send(st,line('421',n,f'{cmd} :Unknown command'))
            elif not st['registered']: await send(st,line('451',n,':You have not registered'))
            elif cmd=='JOIN':
                if not a: await send(st,line('461',n,'JOIN :Not enough parameters')); continue
                for name in a[0].split(','):
                    c=chan(name)
                    if not c:
                        await send(st,line('403',n,f'{name} :No such channel')); continue
                    wspace=core.db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
                    role=core.role_of(st['user']['id'],c['workspace_id'])
                    joined=core.is_ch_member(st['user']['id'],c['id'])
                    allowed=not c['is_archived'] and not c['is_private'] and role!='guest' and (joined or role or wspace['join_mode']=='open')
                    if not allowed: await send(st,line('403',n,f'{name} :No such channel')); continue
                    if not role and wspace['join_mode']=='open':
                        with core.tx() as x: x.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(c['workspace_id'],st['user']['id'],'member',core.now()))
                    if not joined:
                        with core.tx() as x:
                            x.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(c['id'],st['user']['id'],core.now()))
                            core.emit(x,c['id'],'member.joined',{'user_id':st['user']['id'],'user':core.user_obj(st['user'])})
                    st['joined'][c['id']]=name; await send(st,f':{n}!{st["username"]}@huddle JOIN {name}\r\n'); await names(st,name)
            elif cmd=='PRIVMSG':
                if len(a)<2: await send(st,line('461',n,'PRIVMSG :Not enough parameters')); continue
                target,body=a[0],a[1]
                if not body.strip(): await send(st,line('412',n,':No text to send')); continue
                if not target.startswith('#'):
                    await send(st,line('401',n,f'{target} :No such nick')); continue
                c=chan(target)
                if not c or c['id'] not in st['joined'] or c['is_archived']: await send(st,line('404',n,f'{target} :Cannot send to channel')); continue
                with core.tx() as x:
                    x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(c['id'],st['user']['id'],body,None,core.now()))
                    mid=x.execute('SELECT last_insert_rowid()').fetchone()[0]
                    mr=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
                    core.resolve_mentions(x,body,st['user']['id'],c['workspace_id'],c['id'],mid)
                    mr=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
                    frame=core.emit(x,c['id'],'message.created',{'message':core.message_obj(mr)})
                    x.execute('UPDATE messages SET event_id=? WHERE id=?',(frame['event_id'],mid))
                    IRC_PREFIX[mid]=(n,st['username'])
                    IRC_ORIGIN[mid]=st
            elif cmd=='NAMES':
                await names(st,a[0] if a else '*')
            elif cmd=='WHO': await send(st,line('315',n,f'{a[0] if a else "*"} :End of /WHO list'))
            elif cmd=='MODE':
                if not a: await send(st,line('461',n,'MODE :Not enough parameters')); continue
                if a[0].startswith('#') and a[0] not in st['joined'].values(): await send(st,line('403',n,f'{a[0]} :No such channel'))
                else: await send(st,line('324' if a[0].startswith('#') else '221',n,f'{a[0]} +nt' if a[0].startswith('#') else '+i'))
            elif cmd=='TOPIC':
                if not a: await send(st,line('461',n,'TOPIC :Not enough parameters')); continue
                c=chan(a[0])
                if not c or c['id'] not in st['joined']: await send(st,line('403',n,f'{a[0]} :No such channel'))
                elif c['topic']: await send(st,line('332',n,f'{a[0]} :{c["topic"]}'))
                else: await send(st,line('331',n,f'{a[0]} :No topic is set'))
            elif cmd=='LIST':
                await send(st,line('321',n,'Channel :Users Name'))
                for c in core.db().execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.is_dm=0 ORDER BY c.id'):
                    if core.is_ch_member(st['user']['id'],c['id']):
                        count=core.db().execute('SELECT COUNT(*) n FROM channel_members WHERE channel_id=?',(c['id'],)).fetchone()['n']
                        await send(st,line('322',n,f'#{c["slug"]}/{c["name"]} {count} :{c["topic"]}'))
                await send(st,line('323',n,':End of /LIST'))
    finally:
        
        if st in CONNS: CONNS.remove(st); w.close(); await w.wait_closed()
async def main():
    s=await asyncio.start_server(handle,'0.0.0.0',6667,reuse_address=True)
    task=asyncio.create_task(event_poller())
    async with s: await s.serve_forever()
if __name__=='__main__': asyncio.run(main())

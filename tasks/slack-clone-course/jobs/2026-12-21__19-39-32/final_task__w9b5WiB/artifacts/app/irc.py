import asyncio, os, re, sqlite3, json
from core import db, token_user, now, user_obj, msg_obj
CONNS=set()
IRC_ORIGIN={}
IRC_PREFIX={}
KNOWN={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
def parse(line):
    line=line.rstrip('\r\n')
    if line.startswith(':') and ' ' in line: line=line.split(' ',1)[1]
    if not line:return None,[]
    a=line.split(' :',1)
    head=a[0].split()
    if len(a)>1: head.append(a[1])
    return head[0].upper(),head[1:]
async def send(w,line):
    try:w.write((':huddle '+line+'\r\n').encode()); await w.drain()
    except:pass
async def raw(w,line):
    try:w.write((line+'\r\n').encode()); await w.drain()
    except:pass
def target(st): return st.get('nick') or '*'
def find(c,name):
    m=re.fullmatch(r'#([^/]+)/([^/]+)',name or '')
    if not m:return None
    return c.execute('select ch.*,w.slug,w.name wn from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=? and ch.is_dm=0',(m.group(1),m.group(2))).fetchone()
def prefix(st): return f":{st.get('nick')}!{st.get('user') or st['account']['username']}@huddle"
async def register(w,st):
    if st.get('registered') or not(st.get('account') and st.get('nick') and st.get('user')): return False
    st['registered']=True; n=st['nick']; u=st['user']
    for x in [f"001 {n} :Welcome to the Huddle IRC gateway {n}!{u}@huddle",f"002 {n} :Your host is huddle",f"003 {n} :This server was created today",f"004 {n} huddle huddle-1.0 o nt",f"005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server",f"422 {n} :MOTD File is missing"]: await send(w,x)
    return True
async def names(w,st,name):
    vals=[]
    for x in CONNS:
        if getattr(x,'_joined',{}).get(name) and getattr(x,'_state',{}).get('registered'): vals.append(x._state['nick'])
    await send(w,f"353 {target(st)} = {name} :"+' '.join(vals)); await send(w,f"366 {target(st)} {name} :End of /NAMES list")
async def client(r,w):
    c=db(); st={'account':None,'nick':None,'user':None,'registered':False}; w._state=st; w._joined={}; w._irc_sent=set()
    CONNS.add(w)
    stop=asyncio.Event()
    async def bridge():
        seq=c.execute('select coalesce(max(seq),0) from events').fetchone()[0]
        while not stop.is_set():
            for ev in c.execute("select seq,channel_id,payload from events where seq>? order by seq",(seq,)).fetchall():
                seq=ev['seq']
                try: frame=json.loads(ev['payload'])
                except: continue
                if frame.get('type')!='message.created': continue
                msg=frame.get('message') or {}
                mid=msg.get('id') or frame.get('message_id')
                for q in list(CONNS):
                    name=next((n for n,cid in getattr(q,'_joined',{}).items() if cid==ev['channel_id']),None)
                    if not name: continue
                    if IRC_ORIGIN.get(mid) is q: continue
                    pref=IRC_PREFIX.get(mid)
                    if pref: await raw(q,f"{pref} PRIVMSG {name} :{msg.get('body','')}")
                    else:
                        au=c.execute('select username from users where id=?',(msg.get('author_id'),)).fetchone()
                        if au: await raw(q,f":{au['username']}!{au['username']}@huddle PRIVMSG {name} :{msg.get('body','')}")
            await asyncio.sleep(.05)
    bridge_task=asyncio.create_task(bridge())
    try:
      while True:
        line_bytes=await r.readline()
        if not line_bytes:break
        cmd,args=parse(line_bytes.decode(errors='replace'))
        if not cmd:continue
        if cmd not in KNOWN:
            await send(w,f"421 {target(st)} {cmd} :Unknown command");continue
        if cmd=='PASS':
            if st['registered']: await send(w,f"462 {st['nick']} :You may not reregister");continue
            if not args: await send(w,'461 * PASS :Not enough parameters');continue
            u=token_user(c,args[0])
            if not u: await send(w,'464 * :Password incorrect')
            else: st['account']=u
            await register(w,st);continue
        if cmd=='NICK':
            if st['registered']:
                if not args: await send(w,f"431 {target(st)} :No nickname given");continue
            if not args: await send(w,f"431 {target(st)} :No nickname given");continue
            n=args[0]
            if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`{}|]{1,30}',n): await send(w,f"432 {target(st)} {n} :Erroneous nickname");continue
            if any((getattr(x,'_state',{}).get('nick') or '').lower()==n.lower() and x is not w for x in CONNS): await send(w,f"433 {target(st)} {n} :Nickname is already in use");continue
            old=st.get('nick'); st['nick']=n
            if st['registered']: await raw(w,f"{prefix({'nick':old,'user':st['user'],'account':st['account']})} NICK :{n}")
            else:
                if st['account'] is None and st.get('user'): await send(w,f"464 {n} :Password incorrect")
                await register(w,st)
            continue
        if cmd=='USER':
            if st['registered']: await send(w,f"462 {st['nick']} :You may not reregister");continue
            if not args: await send(w,f"461 {target(st)} USER :Not enough parameters");continue
            st['user']=args[0]
            if st['account'] is None: await send(w,f"464 {target(st)} :Password incorrect")
            await register(w,st);continue
        if cmd=='PING':
            await send(w,'PONG huddle :'+(args[-1] if args else ''));continue
        if cmd=='PONG':continue
        if cmd=='QUIT':break
        if not st['registered']:
            if cmd in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'): await send(w,f"451 {target(st)} :You have not registered")
            continue
        if cmd=='JOIN':
            if not args: await send(w,f"461 {st['nick']} JOIN :Not enough parameters");continue
            for name in args[0].split(','):
                x=find(c,name)
                if not x: await send(w,f"403 {st['nick']} {name} :No such channel");continue
                cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],st['account']['id'])).fetchone()
                if x['is_archived'] or x['is_private'] or x['is_dm']:
                    if not cm: await send(w,f"403 {st['nick']} {name} :No such channel");continue
                else:
                    wm=c.execute('select role from members where workspace_id=? and user_id=?',(x['workspace_id'],st['account']['id'])).fetchone()
                    if not wm:
                        mode=c.execute('select join_mode from workspaces where id=?',(x['workspace_id'],)).fetchone()
                        if not mode or mode['join_mode']!='open': await send(w,f"403 {st['nick']} {name} :No such channel");continue
                        c.execute('insert into members values(?,?,?,?)',(x['workspace_id'],st['account']['id'],'member',now()))
                before=cm
                c.execute('insert or ignore into channel_members values(?,?,?)',(x['id'],st['account']['id'],now()))
                if not before:
                    eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(x['id'],)).fetchone()[0]
                    u=user_obj(st['account']); payload={'type':'member.joined','event_id':eid,'channel_id':x['id'],'user_id':st['account']['id'],'user':u}
                    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(x['id'],eid,'member.joined',json.dumps(payload)))
                w._joined[name]=x['id']; await raw(w,f"{prefix(st)} JOIN {name}"); await names(w,st,name)
        elif cmd=='NAMES':
            if not args: await send(w,f"366 {st['nick']} * :End of /NAMES list")
            elif args[0] in w._joined: await names(w,st,args[0])
            else: await send(w,f"366 {st['nick']} {args[0]} :End of /NAMES list")
        elif cmd=='WHO':
            m=args[0] if args else '*'; await send(w,f"315 {st['nick']} {m} :End of /WHO list")
        elif cmd=='LIST':
            await send(w,f"321 {st['nick']} Channel :Users Name")
            for name,cid in list(w._joined.items()):
                x=c.execute('select topic from channels where id=?',(cid,)).fetchone()
                count=c.execute('select count(*) from channel_members where channel_id=?',(cid,)).fetchone()[0]
                await send(w,f"322 {st['nick']} {name} {count} :{x['topic'] if x else ''}")
            await send(w,f"323 {st['nick']} :End of /LIST")
        elif cmd=='TOPIC':
            if not args: await send(w,f"461 {st['nick']} TOPIC :Not enough parameters");continue
            x=find(c,args[0])
            if args[0] not in w._joined or not x: await send(w,f"403 {st['nick']} {args[0]} :No such channel")
            elif x['topic']: await send(w,f"332 {st['nick']} {args[0]} :{x['topic']}")
            else: await send(w,f"331 {st['nick']} {args[0]} :No topic is set")
        elif cmd=='MODE':
            if not args: await send(w,f"461 {st['nick']} MODE :Not enough parameters")
            elif args[0].startswith('#'):
                if args[0] in w._joined: await send(w,f"324 {st['nick']} {args[0]} +nt")
                else: await send(w,f"403 {st['nick']} {args[0]} :No such channel")
            else: await send(w,f"221 {st['nick']} +i")
        elif cmd=='PRIVMSG':
            if len(args)<2: await send(w,f"461 {st['nick']} PRIVMSG :Not enough parameters");continue
            if not args[0].startswith('#'):
                await send(w,f"401 {st['nick']} {args[0]} :No such nick/channel");continue
            x=find(c,args[0])
            if not x:
                mm=re.fullmatch(r'#([^/]+)/([^/]+)',args[0])
                known=bool(mm and c.execute('select 1 from channels ch join workspaces ws on ws.id=ch.workspace_id where ws.slug=? and ch.name=?',(mm.group(1),mm.group(2))).fetchone())
                code='404' if known else '401'
                text='Cannot send to channel' if known else 'No such nick/channel'
                await send(w,f"{code} {st['nick']} {args[0]} :{text}");continue
            if args[0] not in w._joined:
                await send(w,f"404 {st['nick']} {args[0]} :Cannot send to channel");continue
            if x and args[0] in w._joined:
                body=args[1]; eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(x['id'],)).fetchone()[0]
                c.execute('insert into messages(channel_id,author_id,body,event_id,created_at) values(?,?,?,?,?)',(x['id'],st['account']['id'],body,eid,now()))
                mid=c.execute('select last_insert_rowid()').fetchone()[0]
                mr=c.execute('select * from messages where id=?',(mid,)).fetchone()
                import re as _re
                for mm in _re.finditer(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body):
                    uu=c.execute('select id from users where username=?',(mm.group(1).split('-',1)[0],)).fetchone()
                    if uu and uu['id']!=st['account']['id'] and c.execute('select 1 from members where workspace_id=? and user_id=?',(x['workspace_id'],uu['id'])).fetchone():
                        c.execute('insert or ignore into mentions(message_id,user_id) values(?,?)',(mid,uu['id']))
                mr=c.execute('select * from messages where id=?',(mid,)).fetchone()
                payload={'type':'message.created','event_id':eid,'channel_id':x['id'],'message':msg_obj(c,mr)}
                c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(x['id'],eid,'message.created',json.dumps(payload)))
                w._irc_sent.add(mid)
                # delivery is handled by the shared event bridge
    finally:
      stop.set(); bridge_task.cancel(); CONNS.discard(w); c.close(); w.close()
async def main():
    server=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
    async with server: await server.serve_forever()
asyncio.run(main())

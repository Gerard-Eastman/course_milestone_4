import asyncio,re,sqlite3,os
import core
OPEN=[]; NICKS=set(); IRC_AUTHORS={}
def line(w,x): w.write((':huddle '+x+'\r\n').encode())
def target(s): return s['nick'] or '*'
def parse(x):
 x=x.decode(errors='ignore').strip('\r\n')
 if x.startswith(':') and ' ' in x: x=x.split(' ',1)[1]
 z=x.split(' '); out=[]; i=1
 while i<len(z):
  if z[i].startswith(':'): out.append(' '.join(z[i:])[1:]); break
  if z[i]!='': out.append(z[i])
  i+=1
 return (z[0].upper() if z else '',out)
def tokuser(t):
 return core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
def channel(name):
 if not name.startswith('#') or '/' not in name[1:]: return None
 slug,cn=name[1:].split('/',1)
 return core.db().execute('SELECT c.*,w.slug,w.name ws,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,cn)).fetchone()
async def register(s):
 if s['user'] and s['nick'] and s['uname'] and not s['reg']:
  s['reg']=True; NICKS.add(s['nick'].lower())
  n=s['nick']; u=s['uname']
  for z in [f'001 {n} :Welcome to the Huddle IRC gateway {n}!{u}@huddle',f'002 {n} :Your host is huddle',f'003 {n} :This server was created today',f'004 {n} huddle huddle-1.0 o nt',f'005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server',f'422 {n} :MOTD File is missing']: line(s['w'],z)
  await s['w'].drain()
async def client(r,w):
 s={'w':w,'user':None,'nick':None,'uname':None,'reg':False,'joined':set()}; OPEN.append(s)
 try:
  while 1:
   b=await r.readline()
   if not b: break
   c,a=parse(b); n=target(s)
   if c=='PASS':
    if s['reg']: line(s['w'],f'462 {n} :You may not reregister')
    elif not a: line(s['w'],'461 * PASS :Not enough parameters')
    elif not tokuser(a[0]): line(s['w'],'464 * :Password incorrect')
    else:
     s['user']=tokuser(a[0])
     await register(s)
   elif c=='NICK':
    if s['reg']:
     if not a: line(s['w'],f'431 {n} :No nickname given')
     elif not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\^\{\}\|`]{1,30}',a[0]): line(s['w'],f'432 {n} {a[0]} :Erroneous nickname')
     elif a[0].lower() in NICKS and a[0].lower()!=str(s['nick']).lower(): line(s['w'],f'433 {n} {a[0]} :Nickname is already in use')
     else: old=s['nick']; NICKS.discard(old.lower()); s['nick']=a[0]; NICKS.add(a[0].lower()); s['w'].write(f':{old}!{s["uname"]}@huddle NICK :{a[0]}\r\n'.encode()); await s['w'].drain()
    elif not a: line(s['w'],f'431 {n} :No nickname given')
    elif not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\^\{\}\|`]{1,30}',a[0]): line(s['w'],f'432 {n} {a[0]} :Erroneous nickname')
    elif a[0].lower() in NICKS: line(s['w'],f'433 {n} {a[0]} :Nickname is already in use')
    else:
     s['nick']=a[0]
     if s['uname'] and not s['user']: line(s['w'],f'464 {s["nick"]} :Password incorrect')
     else: await register(s)
   elif c=='USER':
    if s['reg']: line(s['w'],f'462 {n} :You may not reregister')
    elif not a: line(s['w'],f'461 {n} USER :Not enough parameters')
    else:
     s['uname']=a[0]
     if s['nick'] and not s['user']: line(s['w'],f'464 {s["nick"]} :Password incorrect')
     else: await register(s)
   elif c=='PING':
    line(s['w'],f'PONG huddle :{a[0] if a else ""}')
   elif c=='PONG': pass
   elif c=='QUIT': break
   elif c not in ('JOIN','NAMES','WHO','LIST','TOPIC','MODE','PRIVMSG'):
    line(s['w'],f'421 {n} {c} :Unknown command')
   elif not s['reg']: line(s['w'],f'451 {n} :You have not registered')
   elif c=='JOIN':
    if not a: line(s['w'],f'461 {n} JOIN :Not enough parameters'); continue
    for name in a[0].split(','):
     ch=channel(name)
     if not ch or ch['is_archived'] or ch['is_private'] and not core.is_ch_member(s['user']['id'],ch['id']):
      line(s['w'],f'403 {n} {name} :No such channel'); continue
     if not core.is_ch_member(s['user']['id'],ch['id']):
      role=core.role_of(s['user']['id'],ch['workspace_id'])
      if role=='guest' or (not role and ch['join_mode']!='open'): line(s['w'],f'403 {n} {name} :No such channel'); continue
      with core.tx() as x:
       if not role and ch['join_mode']=='open':
        x.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(ch['workspace_id'],s['user']['id'],'member',core.now()))
       x.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],s['user']['id'],core.now()))
       core.emit(x,ch['id'],'member.joined',{'user_id':int(s['user']['id']),'user':core.user_obj(s['user'])})
     s['joined'].add(ch['id']); wname=f':{s["nick"]}!{s["uname"]}@huddle JOIN {name}\r\n'; w.write(wname.encode())
     ns=' '.join(x['nick'] for x in OPEN if ch['id'] in x['joined'] and x['nick']); line(s['w'],f'353 {n} = {name} :{ns}'); line(s['w'],f'366 {n} {name} :End of NAMES list')
   elif c=='NAMES':
    name=a[0] if a else '*'; ch=channel(name)
    if ch and ch['id'] in s['joined']:
     ns=' '.join(x['nick'] for x in OPEN if ch['id'] in x['joined'] and x['nick']); line(s['w'],f'353 {n} = {name} :{ns}')
    line(s['w'],f'366 {n} {name} :End of NAMES list')
   elif c=='PRIVMSG':
    if len(a)<2: line(s['w'],f'461 {n} PRIVMSG :Not enough parameters')
    else:
     name,body=a[0],a[1]; ch=channel(name)
     if not ch:
      if name.startswith('#'): line(s['w'],f'404 {n} {name} :Cannot send to channel')
      else: line(s['w'],f'401 {n} {name} :No such nick/channel')
     elif ch['id'] not in s['joined'] or ch['is_archived']: line(s['w'],f'404 {n} {name} :Cannot send to channel')
     elif not isinstance(body,str) or not body.strip(): line(s['w'],f'412 {n} :No text to send')
     else:
      with core.tx() as x:
       mid=x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],s['user']['id'],body,None,core.now())).lastrowid
       for mi in core.resolve_mentions(body,s['user']['id'],ch['workspace_id'],ch['id']): x.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(mid,mi))
       eid,frame=core.emit(x,ch['id'],'message.created',{'message':core.message_obj(x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
       x.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
       IRC_AUTHORS[mid]=(s['nick'],s['uname'])
      await s['w'].drain()
   elif c=='WHO': line(s['w'],f'315 {n} {a[0] if a else "*"} :End of /WHO list')
   elif c=='LIST':
    line(s['w'],f'321 {n} Channel :Users Name'); line(s['w'],f'323 {n} :End of /LIST')
   elif c in ('TOPIC','MODE'):
    if not a: line(s['w'],f'461 {n} {c} :Not enough parameters')
    elif c=='MODE' and not a[0].startswith('#'): line(s['w'],f'221 {n} +i')
    else: line(s['w'],f'403 {n} {a[0]} :No such channel')
 finally:
  if s['nick']: NICKS.discard(s['nick'].lower())
  OPEN.remove(s); w.close(); await w.wait_closed()

async def event_loop():
 pos=core.db().execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
 while True:
  try:
   rows=core.db().execute('SELECT seq,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
   for row in rows:
    pos=row['seq']
    try: f=__import__('json').loads(row['payload'])
    except Exception: continue
    if f.get('type')!='message.created': continue
    m=f.get('message') or {}; ch=core.db().execute('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(f.get('channel_id'),)).fetchone()
    u=core.db().execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone()
    if not ch or not u: continue
    name='#'+ch['slug']+'/'+ch['name']
    author_nick,author_user=IRC_AUTHORS.get(m.get('id'),((m.get('author') or {}).get('username',u['username']),(m.get('author') or {}).get('username',u['username'])))
    for st in list(OPEN):
     if st.get('reg') and f.get('channel_id') in st.get('joined',set()):
      for bodyline in str(m.get('body','')).split('\n'):
       st['w'].write(f':{author_nick}!{author_user}@huddle PRIVMSG {name} :{bodyline}\r\n'.encode())
      await st['w'].drain()
  except Exception: pass
  await asyncio.sleep(.1)
async def main():
 srv=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
 asyncio.create_task(event_loop())
 async with srv: await srv.serve_forever()
asyncio.run(main())

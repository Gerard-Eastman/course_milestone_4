import asyncio,os,os.path,json
from core import db,tx,now,auth_user,user_obj,get_channel,is_ch_member,role_of,emit,can_access,message_obj,resolve_mentions
CONNS=[]; PARENT=os.getppid(); WAKE=asyncio.Event(); OUT={}; NICKRE=r'^[A-Za-z0-9_\-\[\]\\\^\{\}\|`]{1,30}$'

def irc_post(cid,uid,body):
 ch=get_channel(cid)
 if ch['is_archived'] or not can_access(uid,ch): return None
 with tx() as c:
  c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,uid,body,None,now()))
  mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
  for mi in resolve_mentions(body,cid,uid): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,mi))
  row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  mo=message_obj(row); mo['mentions']=resolve_mentions(body,cid,uid)
  eid=emit(c,cid,'message.created',{'message':mo})
  c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
 return mid
async def deliver(row):
 frame=json.loads(row['payload']); m=frame.get('message',{}); mid=m.get('id')
 info=OUT.pop(mid,None)
 if info: sender,prefix=info
 else:
  sender=None
  u=db().execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone()
  prefix=(u['username'] if u else 'user')+'!'+(u['username'] if u else 'user')+'@huddle'
 ch=get_channel(row['channel_id']); name='#'+db().execute('SELECT slug FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['slug']+'/'+ch['name']
 for x in list(CONNS):
  if x is sender or not x.get('registered') or ch['id'] not in x.get('joined',{}): continue
  for line in m.get('body','').split('\n'):
   line=line.replace('\r','')
   if line: await send(x['w'],f':{prefix} PRIVMSG {name} :{line}')
async def irc_tail():
 c=db(); pos=c.execute('SELECT COALESCE(MAX(seq),0) z FROM events').fetchone()['z']; c.close()
 while True:
  try: await asyncio.wait_for(WAKE.wait(),.1)
  except asyncio.TimeoutError: pass
  WAKE.clear(); c=db(); rows=c.execute("SELECT seq,payload,channel_id FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall(); c.close()
  for row in rows:
   pos=row['seq']
   if json.loads(row['payload']).get('type')=='message.created': await deliver(row)

def parse_line(line):
 line=line.rstrip('\r\n')
 if not line:return None,[]
 if line.startswith(':') and ' ' in line:line=line.split(' ',1)[1]
 parts=line.split(' '); cmd=parts[0].upper(); out=[]; i=1
 while i<len(parts):
  if parts[i].startswith(':'):out.append(' '.join(parts[i:])[1:]);break
  if parts[i]!='':out.append(parts[i])
  i+=1
 return cmd,out
async def send(w,s): w.write((s+'\r\n').encode()); await w.drain()
def numeric(n,target,rest): return f':huddle {n} {target} {rest}'
def find_channel(name):
 if not name.startswith('#') or '/' not in name[1:]:return None
 slug,cname=name[1:].split('/',1); c=db(); z=c.execute('SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(slug,cname)).fetchone();c.close();return z
def names(name,cid=None):
 return [x['nick'] for x in CONNS if x.get('registered') and cid in x.get('joined',{})]
async def reg(x):
 if x.get('registered') or not x.get('user') or not x.get('nick') or not x.get('username'):return False
 x['registered']=True;n=x['nick'];u=x['username']
 for code,text in [('001',f':Welcome to the Huddle IRC gateway {n}!{u}@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]:await send(x['w'],numeric(code,n,text))
 return True
async def names_reply(x,name,cid):
 ns=' '.join(names(name,cid))
 await send(x['w'],numeric('353',x['nick'],f'= {name} :{ns}'))
 await send(x['w'],numeric('366',x['nick'],f'{name} :End of /NAMES list'))
async def join(x,name):
 ch=find_channel(name)
 if not ch or ch['is_archived'] or ch['is_private'] or ch['is_dm'] or role_of(ch['workspace_id'],x['user']['id'])=='guest': await send(x['w'],numeric('403',x['nick'],f'{name} :No such channel'));return
 if not role_of(ch['workspace_id'],x['user']['id']) and db().execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['join_mode']!='open': await send(x['w'],numeric('403',x['nick'],f'{name} :No such channel'));return
 already=is_ch_member(ch['id'],x['user']['id'])
 if not already:
  with tx() as c:
   if not role_of(ch['workspace_id'],x['user']['id']): c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(ch['workspace_id'],x['user']['id'],'member',now()))
   c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],x['user']['id'],now()))
   emit(c,ch['id'],'member.joined',{'user_id':x['user']['id'],'user':user_obj(x['user'])})
 x['joined'][ch['id']]=name
 await send(x['w'],f":{x['nick']}!{x['username']}@huddle JOIN {name}");await names_reply(x,name,ch['id'])
async def dispatch(x,cmd,a):
 n=x.get('nick') or '*'
 if cmd=='PASS':
  if x.get('registered'):return await send(x['w'],numeric('462',n,':You may not reregister'))
  if not a:return await send(x['w'],numeric('461','*','PASS :Not enough parameters'))
  u=auth_user(a[0])
  if not u:return await send(x['w'],numeric('464',n,':Password incorrect'))
  x['user']=u;return await reg(x)
 if cmd=='NICK':
  if x.get('registered'):
   if not a:return await send(x['w'],numeric('431',n,':No nickname given'))
   nn=a[0]
   if not __import__('re').match(NICKRE,nn):return await send(x['w'],numeric('432',n,f'{nn} :Erroneous nickname'))
   if any(y is not x and y.get('nick','').lower()==nn.lower() for y in CONNS):return await send(x['w'],numeric('433',n,f'{nn} :Nickname is already in use'))
   old=x['nick'];x['nick']=nn;return await send(x['w'],f":{old}!{x['username']}@huddle NICK :{nn}")
  if not a:return await send(x['w'],numeric('431',n,':No nickname given'))
  nn=a[0]
  if not __import__('re').match(NICKRE,nn):return await send(x['w'],numeric('432',n,f'{nn} :Erroneous nickname')); 
  if any(y is not x and y.get('nick','').lower()==nn.lower() for y in CONNS):return await send(x['w'],numeric('433',n,f'{nn} :Nickname is already in use'))
  x['nick']=nn
  if x.get('username') and not x.get('user'):return await send(x['w'],numeric('464',nn,':Password incorrect'))
  return await reg(x)
 if cmd=='USER':
  if x.get('registered'):return await send(x['w'],numeric('462',n,':You may not reregister'))
  if not a:return await send(x['w'],numeric('461',n,'USER :Not enough parameters'))
  x['username']=a[0]
  if x.get('nick') and not x.get('user'):return await send(x['w'],numeric('464',x['nick'],':Password incorrect'))
  return await reg(x)
 if cmd=='PRIVMSG':
  if not x.get('registered'):return await send(x['w'],numeric('451',n,':You have not registered'))
  if len(a)<2:return await send(x['w'],numeric('461',n,'PRIVMSG :Not enough parameters'))
  target=a[0]; text=a[1]
  if not target.startswith('#'):return await send(x['w'],numeric('401',n,f'{target} :No such nick/channel'))
  ch=find_channel(target)
  if not ch or ch['id'] not in x['joined']:return await send(x['w'],numeric('404',n,f'{target} :Cannot send to channel'))
  if not text.strip():return await send(x['w'],numeric('412',n,':No text to send'))
  mid=irc_post(ch['id'],x['user']['id'],text)
  if mid is None:return await send(x['w'],numeric('404',n,f'{target} :Cannot send to channel'))
  OUT[mid]=(x,f"{x['nick']}!{x['username']}@huddle"); WAKE.set(); return
 if cmd=='PING':return await send(x['w'],':huddle PONG huddle :'+(a[0] if a else ''))
 if cmd=='PONG':return
 if cmd=='QUIT':raise EOFError()
 if cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):return await send(x['w'],numeric('421',n,f'{cmd} :Unknown command'))
 if not x.get('registered'):return await send(x['w'],numeric('451',n,':You have not registered'))
 if cmd=='JOIN':
  if not a:return await send(x['w'],numeric('461',n,'JOIN :Not enough parameters'))
  for z in a[0].split(','):await join(x,z)
 elif cmd=='NAMES':
  if not a:return await send(x['w'],numeric('366',n,'* :End of /NAMES list'))
  ch=find_channel(a[0])
  if ch and ch['id'] in x['joined']:await names_reply(x,a[0],ch['id'])
  else:await send(x['w'],numeric('366',n,f'{a[0]} :End of /NAMES list'))
 elif cmd=='WHO':await send(x['w'],numeric('315',n,f'{a[0] if a else "*"} :End of /WHO list'))
 elif cmd=='LIST':
  await send(x['w'],numeric('321',n,'Channel :Users Name'));c=db(); rows=c.execute('SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id JOIN channel_members cm ON cm.channel_id=ch.id WHERE cm.user_id=? ORDER BY ch.id',(x['user']['id'],)).fetchall();c.close()
  for z in rows:await send(x['w'],numeric('322',n,f'#{z["slug"]}/{z["name"]} 1 :{z["topic"]}'))
  await send(x['w'],numeric('323',n,':End of /LIST'))
 elif cmd in ('TOPIC','MODE'):
  if not a:return await send(x['w'],numeric('461',n,f'{cmd} :Not enough parameters'))
  if cmd=='MODE' and not a[0].startswith('#'):return await send(x['w'],numeric('221',n,'+i'))
  ch=find_channel(a[0])
  if not ch or ch['id'] not in x['joined']:return await send(x['w'],numeric('403',n,f'{a[0]} :No such channel'))
  if cmd=='MODE':await send(x['w'],numeric('324',n,f'{a[0]} +nt'))
  elif ch['topic']:await send(x['w'],numeric('332',n,f'{a[0]} :{ch["topic"]}'))
  else:await send(x['w'],numeric('331',n,f'{a[0]} :No topic is set'))
async def handle(r,w):
 x={'w':w,'nick':None,'username':None,'user':None,'registered':False,'joined':{}};CONNS.append(x)
 try:
  while True:
   line=await r.readline()
   if not line:break
   try:
    cmd,a=parse_line(line.decode(errors='ignore'))
    if cmd:await dispatch(x,cmd,a)
   except EOFError:break
 finally:CONNS.remove(x);w.close();await w.wait_closed()
async def main():
 global PARENT
 srv=await asyncio.start_server(handle,'0.0.0.0',6667,reuse_address=True)
 asyncio.create_task(irc_tail())
 async with srv:await srv.serve_forever()
if __name__=='__main__':asyncio.run(main())

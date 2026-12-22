import asyncio,os,re
from core import db
CONNS=set()
NICKED={}
META={}
def line(code,target,text=''):
 return f':huddle {code} {target} {text}\r\n'
def parse(x):
 x=x.rstrip('\r\n')
 if x.startswith(':'): x=x.split(' ',1)[1] if ' ' in x else ''
 if ' :' in x:
  a,b=x.split(' :',1);return a.split()+[b]
 return x.split()
async def send(w,x):
 w.write(x.encode());await w.drain()
async def client(reader,w):
 CONNS.add(w);user=None;nick=None;uname=None;registered=False;joined=set();META[w]=(lambda: None)
 async def reg():
  nonlocal registered
  if not registered and user and nick and uname:
   if nick.lower() in NICKED and NICKED[nick.lower()] is not w:return
   registered=True;NICKED[nick.lower()]=w
   await send(w,line('001',nick,f':Welcome to the Huddle IRC gateway {nick}!{uname}@huddle'))
   await send(w,line('002',nick,':Your host is huddle'));await send(w,line('003',nick,':This server was created today'))
   await send(w,line('004',nick,'huddle huddle-1.0 o nt'));await send(w,line('005',nick,'CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'));await send(w,line('422',nick,':MOTD File is missing'))
 async def target():return nick or '*'
 try:
  while True:
   raw=await reader.readline()
   if not raw:break
   a=parse(raw.decode(errors='replace'))
   if not a:continue
   cmd=a[0].upper();args=a[1:];t=await target()
   if cmd=='PASS':
    if registered:await send(w,line('462',t,':You may not reregister'));continue
    if not args:await send(w,line('461',t,'PASS :Not enough parameters'));continue
    c=db();u=c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(args[0],)).fetchone();c.close()
    if not u:await send(w,line('464',t,':Password incorrect'))
    else:user=u
   elif cmd=='NICK':
    if not args:await send(w,line('431',t,':No nickname given'));continue
    n=args[0]
    if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`\{\}\|]{1,30}',n):await send(w,line('432',t,n+' :Erroneous nickname'));continue
    if n.lower() in NICKED and NICKED[n.lower()] is not w:await send(w,line('433',t,n+' :Nickname is already in use'));continue
    old=nick;nick=n
    if registered:
     del NICKED[old.lower()];NICKED[n.lower()]=w;await send(w,f':{old}!{uname}@huddle NICK :{n}\r\n')
    elif user and uname:await reg()
    elif uname and not user:await send(w,line('464',nick,':Password incorrect'))
   elif cmd=='USER':
    if registered:await send(w,line('462',t,':You may not reregister'));continue
    if not args:await send(w,line('461',t,'USER :Not enough parameters'));continue
    uname=args[0]
    if user and nick:await reg()
    elif not user:await send(w,line('464',nick or '*',':Password incorrect'))
   elif cmd=='PING':
    await send(w,f':huddle PONG huddle :{args[-1] if args else ""}\r\n')
   elif cmd in ('PONG',):pass
   elif cmd=='QUIT':break
   elif not registered:
    if cmd not in ('PASS','NICK','USER'):
     await send(w,line('421' if cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE') else '451',t,(cmd+' :Unknown command') if cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE') else ':You have not registered'))
   elif cmd=='JOIN':
    if not args:await send(w,line('461',t,'JOIN :Not enough parameters'));continue
    c=db()
    for name in args[0].split(','):
     m=re.fullmatch(r'#([^/]+)/([^/]+)',name);ch=None
     if m:ch=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone()
     if not ch:await send(w,line('403',nick,name+ ' :No such channel'));continue
     cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],user['id'])).fetchone()
     if not cm:
      if ch['is_private'] or ch['is_archived']:await send(w,line('403',nick,name+' :No such channel'));continue
      wm=c.execute('select * from members where workspace_id=? and user_id=?',(ch['workspace_id'],user['id'])).fetchone()
      if not wm:
       ws=c.execute('select join_mode from workspaces where id=?',(ch['workspace_id'],)).fetchone()
       if not ws or ws['join_mode']!='open':await send(w,line('403',nick,name+' :No such channel'));continue
       c.execute('insert into members values(?,?,?)',(ch['workspace_id'],user['id'],'member'))
      c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],user['id']));eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'member.joined','event_id':eid,'channel_id':ch['id'],'user_id':user['id']};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'member.joined',__import__('json').dumps(payload)));c.commit()
     joined.add(ch['id']);META[w]=(user['id'],nick,uname,joined);rows=c.execute('select u.username from users u join channel_members x on x.user_id=u.id where x.channel_id=?',(ch['id'],)).fetchall();names=' '.join(x[0] for x in rows)
     await send(w,f':{nick}!{uname}@huddle JOIN {name}\r\n');await send(w,line('353',nick,f'= {name} :{names}'));await send(w,line('366',nick,f'{name} :End of /NAMES list'))
    c.close()
   elif cmd=='PRIVMSG':
    if len(args)<2 or not args[1].strip():
     await send(w,line('412',nick,':No text to send'));continue
    name=args[0];body=args[1];m=re.fullmatch(r'#([^/]+)/([^/]+)',name);c=db();ch=None
    if m:ch=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone()
    if not name.startswith('#'):
     await send(w,line('401',nick,name+' :No such nick/channel'));c.close();continue
    if not ch or ch['id'] not in joined:
     await send(w,line('404',nick,name+' :Cannot send to channel'));c.close();continue
    eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0]
    c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],user['id'],body,None,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z'),eid))
    mid=c.execute('select last_insert_rowid()').fetchone()[0]
    for nm in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',body):
     z=c.execute('select u.id from users u join members m on m.user_id=u.id where u.username=? and m.workspace_id=?',(nm,ch['workspace_id'])).fetchone()
     if z and z[0]!=user['id']:c.execute('insert into mentions values(?,?)',(mid,z[0]))
    r=c.execute('select * from messages where id=?',(mid,)).fetchone();mo=__import__('core').message(c,r);mo.pop('event_id',None);mo['mentions']=[z[0] for z in c.execute('select user_id from mentions where message_id=? order by rowid',(mid,))]
    payload={'type':'message.created','event_id':eid,'channel_id':ch['id'],'message':mo}
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'message.created',__import__('json').dumps(payload)));c.commit();c.close()
   elif cmd=='NAMES':
    name=args[0] if args else '*';m=re.fullmatch(r'#([^/]+)/([^/]+)',name);ch=None;c=db()
    if m:ch=c.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone()
    if ch and ch['id'] in joined:
     rows=c.execute('select u.username from users u join channel_members x on x.user_id=u.id where x.channel_id=?',(ch['id'],)).fetchall();await send(w,line('353',nick,f'= {name} :{" ".join(x[0] for x in rows)}'))
    await send(w,line('366',nick,name+' :End of /NAMES list'));c.close()
   elif cmd=='WHO':await send(w,line('315',nick,(args[0] if args else '*')+' :End of /WHO list'))
   elif cmd=='LIST':await send(w,line('321',nick,'Channel :Users Name'));await send(w,line('323',nick,':End of /LIST'))
   elif cmd in ('TOPIC','MODE'):
    if not args:await send(w,line('461',nick,cmd+' :Not enough parameters'))
    elif cmd=='MODE' and not args[0].startswith('#'):await send(w,line('221',nick,'+i'))
    else:await send(w,line('403',nick,args[0]+' :No such channel'))
   else:await send(w,line('421',nick,cmd+' :Unknown command'))
 except Exception as e:
  import traceback; traceback.print_exc()
 finally:
  if nick:NICKED.pop(nick.lower(),None)
  META.pop(w,None);CONNS.discard(w);w.close()
async def event_loop():
 last=0
 while True:
  try:
   c=db();rs=c.execute("select id,payload from events where id>? order by id",(last,)).fetchall()
   for row in rs:
    last=row['id']
    import json
    e=json.loads(row['payload'])
    if e.get('type')=='message.created':
     m=e.get('message') or {};ch=c.execute('select c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(e.get('channel_id'),)).fetchone()
     if ch:
      name='#'+ch['slug']+'/'+ch['name'];body=m.get('body','');au=c.execute('select username from users where id=?',(m.get('author_id'),)).fetchone();an=au[0] if au else 'huddle'
      for q in list(CONNS):
       meta=META.get(q)
       if meta and e.get('channel_id') in meta[3]:
        q.write(f':{an}!{an}@huddle PRIVMSG {name} :{body}\r\n'.encode())
        try: await q.drain()
        except: pass
   c.close()
  except: pass
  await asyncio.sleep(.1)
async def main():
 asyncio.create_task(event_loop())
 s=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
 async with s:await s.serve_forever()
asyncio.run(main())

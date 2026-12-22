import asyncio,os,re
from core import db,tx,now,emit,role_of
CLIENTS=set()
def line(cmd,target,rest=''): return ':huddle '+cmd+' '+target+(' '+rest if rest else '')+'\r\n'
def parse(x):
 if isinstance(x,bytes): x=x.decode('utf-8','replace')
 x=x.strip('\r\n')
 if x.startswith(':'): x=x.split(' ',1)[1] if ' ' in x else ''
 p=x.split(' :',1); a=p[0].split()
 if len(p)>1:a.append(p[1])
 return (a[0].upper(),a[1:])
async def send(c,s):
 c.writer.write(s.encode())
 await c.writer.drain()
 await asyncio.sleep(0)
async def register(c):
 if c.user and c.nick and c.uname and not c.reg:
  c.reg=True; t=c.nick
  for n,x in [('001',':Welcome to the Huddle IRC gateway '+c.nick+'!'+c.uname+'@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]: await send(c,line(n,t,x))
def find(c,n):
 m=re.match(r'^#([^/]+)/(.+)$',n or '')
 if not m:return None
 d=db(); r=d.execute('SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=? AND ch.is_dm=0',(m.group(1),m.group(2))).fetchone();d.close();return r
async def client(reader,writer):
 c=type('C',(),{})();c.reader=reader;c.writer=writer;c.user=None;c.nick=None;c.uname=None;c.reg=False;c.joined={}
 CLIENTS.add(c)
 try:
  while True:
   z=await reader.readline()
   if not z:break
   cmd,a=parse(z.decode('utf-8','replace'))
   target=c.nick or '*'
   if cmd=='PASS':
    if c.reg: await send(c,line('462',target,':You may not reregister'));continue
    if not a: await send(c,line('461','*','PASS :Not enough parameters'));continue
    d=db();r=d.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(a[0],)).fetchone();d.close()
    if not r: await send(c,line('464',target,':Password incorrect'))
    else:c.user=r
   elif cmd=='NICK':
    if not a: await send(c,line('431',target,':No nickname given'));continue
    n=a[0]
    if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^{}\|`]{1,30}',n): await send(c,line('432',target,n+' :Erroneous nickname'));continue
    if any(x is not c and x.nick and x.nick.lower()==n.lower() for x in CLIENTS): await send(c,line('433',target,n+' :Nickname is already in use'));continue
    old=c.nick;c.nick=n
    if c.reg and old: await send(c,':'+old+'!'+c.uname+'@huddle NICK :'+n)
    await register(c)
   elif cmd=='USER':
    if c.reg: await send(c,line('462',target,':You may not reregister'));continue
    if not a: await send(c,line('461',target,'USER :Not enough parameters'));continue
    c.uname=a[0];await register(c)
   elif cmd=='PASS': pass
   elif cmd=='PING':
    await send(c,':huddle PONG huddle :'+(a[0] if a else ''))
   elif cmd=='PONG': pass
   elif cmd=='QUIT': break
   elif cmd in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE') and not c.reg: await send(c,line('451',target,':You have not registered'))
   elif cmd=='JOIN':
    ch=find(c,a[0] if a else '')
    if not ch: await send(c,line('403',target,(a[0] if a else '')+' :No such channel'));continue
    d=db();ok=d.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],c.user['id'])).fetchone()
    if not ok and not ch['is_private'] and role_of(d,ch['workspace_id'],c.user['id']) in ('owner','admin','member'):
     with tx(d): d.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],c.user['id'],now()))
     ok=True
    d.close()
    if not ok: await send(c,line('403',target,a[0]+' :No such channel'));continue
    c.joined[ch['id']]=a[0];await send(c,':'+c.nick+'!'+c.uname+'@huddle JOIN '+a[0]+'\r\n')
    d=db();names=[x['username'] for x in d.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall()];d.close()
    await send(c,line('353',target,'= '+a[0]+' :'+ ' '.join(names)));await send(c,line('366',target,a[0]+' :End of NAMES list'))
   elif cmd=='NAMES':
    ch=find(c,a[0] if a else '')
    if ch:
     d=db();names=[x['username'] for x in d.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall()];d.close()
     await send(c,line('353',target,'= '+a[0]+' :'+ ' '.join(names)));await send(c,line('366',target,a[0]+' :End of NAMES list'))
   elif cmd=='PRIVMSG':
    ch=find(c,a[0] if a else '')
    if not ch or ch['id'] not in c.joined: await send(c,line('404',target,(a[0] if a else '')+' :Cannot send to channel'));continue
    body=a[1] if len(a)>1 else ''
    d=db()
    with tx(d):
     mid=d.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(ch['id'],c.user['id'],body,None,now())).lastrowid
     mo={'id':mid,'channel_id':ch['id'],'author_id':c.user['id'],'body':body}
     emit(d,ch['id'],'message.created',{'message':mo})
    d.close()
    for x in list(CLIENTS):
     if ch['id'] in x.joined: await send(x,':'+c.nick+'!'+c.uname+'@huddle PRIVMSG '+a[0]+' :'+body)
   elif cmd not in ('CAP',): await send(c,line('421',target,cmd+' :Unknown command'))
 finally:
  CLIENTS.discard(c);writer.close();await writer.wait_closed()
async def event_poller():
 last=0
 while True:
  try:
   d=db(); rows=d.execute("SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq",(last,)).fetchall(); d.close()
   for r in rows:
    last=r['seq']
    if r['channel_id']==0: continue
    import json
    f=json.loads(r['payload'])
    if f.get('type') not in ('message.created','message.reply'): continue
    m=f.get('message') or {}; body=m.get('body',''); aid=m.get('author_id')
    d=db(); u=d.execute('SELECT username FROM users WHERE id=?',(aid,)).fetchone(); ch=d.execute('SELECT w.slug,c.name FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(r['channel_id'],)).fetchone(); d.close()
    if not u or not ch: continue
    name='#'+ch['slug']+'/'+ch['name']
    for x in list(CLIENTS):
     if r['channel_id'] in x.joined:
      await send(x,':'+u['username']+'!'+u['username']+'@huddle PRIVMSG '+name+' :'+body)
  except Exception: pass
  await asyncio.sleep(.05)

async def main():
 asyncio.create_task(event_poller())
 s=await asyncio.start_server(client,'0.0.0.0',6667,reuse_address=True)
 async with s: await s.serve_forever()
if __name__=='__main__':asyncio.run(main())

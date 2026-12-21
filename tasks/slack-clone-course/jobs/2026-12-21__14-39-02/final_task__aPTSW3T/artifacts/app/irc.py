import asyncio,sqlite3,datetime
DB='/app/data/huddle.db'
def db():
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
async def client(reader,writer):
 token=None; nick=None; user=None; joined={}; closed=False
 async def send(x):
  if not writer.is_closing():
   writer.write((x+'\r\n').encode()); await writer.drain()
 async def register():
  nonlocal user
  if user or not token or not nick:return
  r=db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
  if not r: await send(':huddle 464 * :Password incorrect'); return
  user=dict(r)
  for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle oi o b'),('005','CHANTYPES=# PREFIX=(ov)@+'),('422','No MOTD')]:
   await send(':huddle '+n+' '+nick+' :'+text)
 async def poll():
  while not closed:
   try:
    for cid,(name,last) in list(joined.items()):
     rows=db().execute('SELECT e.event_id,e.payload,u.username FROM events e LEFT JOIN messages m ON json_extract(e.payload,"$.message.id")=m.id LEFT JOIN users u ON m.author_id=u.id WHERE e.channel_id=? AND e.event_id>? ORDER BY e.event_id',(cid,last)).fetchall()
     for x in rows:
      import json
      p=json.loads(x['payload']); joined[cid]=(name,x['event_id'])
      if p.get('type') in ('message.created','message.reply') and p.get('message',{}).get('body') is not None:
       author=x['username'] or nick
       await send(':'+author+'!'+author+'@localhost PRIVMSG #'+name+' :'+p['message']['body'])
   except Exception: pass
   await asyncio.sleep(.05)
 task=asyncio.create_task(poll())
 try:
  while not reader.at_eof():
   line=(await reader.readline()).decode(errors='ignore').strip()
   if not line: continue
   p=line.split(' ',2); cmd=p[0].upper(); rest=p[1:]
   if cmd.startswith(':') and len(p)>1: cmd=p[1].upper(); rest=p[2:]
   if cmd=='PASS' and rest:
    token=rest[0]
    if not db().execute('SELECT 1 FROM tokens WHERE token=?',(token,)).fetchone(): await send(':huddle 464 * :Password incorrect')
   elif cmd=='PASS' and not rest: await send(':huddle 461 * PASS :Not enough parameters')
   elif cmd=='NICK' and rest:
    if len(rest[0])>30 or not rest[0][0].isalpha() or any(ch not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_[]\\\\`^{}|' for ch in rest[0]):
     await send(':huddle 432 * '+rest[0]+' :Erroneous nickname'); continue
    nick=rest[0]; await register()
   elif cmd=='USER':
    if not token: await send(':huddle 464 '+(nick or '*')+' :Password incorrect')
    else: await register()
   elif cmd=='PING':
    arg=rest[-1] if rest else 'huddle'
    await send(':huddle PONG huddle :'+arg.lstrip(':'))
   elif cmd=='JOIN' and rest and user:
    name=rest[0].lstrip('#'); parts=name.split('/',1)
    if len(parts)!=2: await send(':huddle 403 '+nick+' '+rest[0]+' :No such channel'); continue
    ws=db().execute('SELECT * FROM workspaces WHERE slug=?',(parts[0],)).fetchone()
    c=db().execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(ws['id'],parts[1])).fetchone() if ws else None
    if not c: await send(':huddle 403 '+nick+' '+rest[0]+' :No such channel'); continue
    member=db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],user['id'])).fetchone()
    if c['is_private'] and not member: continue
    head=db().execute('SELECT COALESCE(MAX(event_id),0) x FROM events WHERE channel_id=?',(c['id'],)).fetchone()['x']
    joined[c['id']]=(name,head)
    await send(':'+nick+'!'+user['username']+'@localhost JOIN #'+name)
    await send(':huddle 332 '+nick+' #'+name+' :'+(c['topic'] or 'No topic'))
    rows=db().execute('SELECT u.username FROM channel_members m JOIN users u ON u.id=m.user_id WHERE m.channel_id=?',(c['id'],)).fetchall()
    await send(':huddle 353 '+nick+' = #'+name+' :'+(' '.join(x['username'] for x in rows)))
    await send(':huddle 366 '+nick+' #'+name+' :End of NAMES')
   elif cmd=='PRIVMSG' and len(rest)>=2 and user:
    target=rest[0].lstrip('#'); body=rest[1].lstrip(':'); parts=target.split('/',1)
    c=db().execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(parts[0],parts[1])).fetchone() if len(parts)==2 else None
    if c and (not c['is_private'] or db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],user['id'])).fetchone()):
     con=db(); con.execute('BEGIN'); t=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z'); mid=con.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(c['id'],user['id'],body,t)).lastrowid; eid=con.execute('SELECT COALESCE(MAX(event_id),0)+1 x FROM messages WHERE channel_id=?',(c['id'],)).fetchone()['x']; con.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid)); con.commit(); con.close()
   elif cmd=='QUIT': break
   elif cmd not in ('PASS','USER','NICK','JOIN','PING','PRIVMSG','NAMES','QUIT','PONG','WHO','LIST','TOPIC','MODE'):
    await send(':huddle 421 '+nick+' '+cmd+' :Unknown command')
   elif cmd=='NAMES' and rest: await send(':huddle 366 '+nick+' '+rest[0]+' :End of NAMES')
 finally:
  closed=True; task.cancel(); writer.close(); await writer.wait_closed()
async def main():
 s=await asyncio.start_server(client,'0.0.0.0',6667)
 async with s: await s.serve_forever()
asyncio.run(main())

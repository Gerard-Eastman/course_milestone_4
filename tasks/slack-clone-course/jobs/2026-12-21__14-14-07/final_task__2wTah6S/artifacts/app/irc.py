import asyncio,sqlite3,os,re,core
DB='/app/data/huddle.db'
clients={}
IRC_JOINED={}
def token_user(tok):
 c=sqlite3.connect(DB);r=c.execute('select u.username from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone();c.close();return r[0] if r else None
async def send(w,line): w.write((':huddle '+line+'\r\n').encode())
async def client(reader,writer):
 nick=None; bridge_stop=False; username=''; user=None; passed=False; registered=False; closed=False; bridge_seen={}
 async def reply(line): await send(writer,line)
 async def bridge():
  seen={}
  while not bridge_stop:
   await asyncio.sleep(.08)
   for cn,nicks in list(IRC_JOINED.items()):
    if nick not in nicks: continue
    if not cn.startswith('#') or '/' not in cn: continue
    slug,name=cn[1:].split('/',1)
    cc=sqlite3.connect(DB);cc.row_factory=sqlite3.Row
    rows=cc.execute('select e.event_id,e.payload from events e join channels c on c.id=e.channel_id join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and e.kind="message.created" order by e.event_id',(slug,name)).fetchall();cc.close()
    if cn not in seen: seen[cn]=bridge_seen.get(cn, rows[-1]['event_id'] if rows else 0)
    for row in rows:
     if row['event_id']<=seen.get(cn,0): continue
     seen[cn]=row['event_id']
     try:
      pl=__import__('json').loads(row['payload']); m=pl.get('message') or {}
      ar=m.get('author') or {}; body=m.get('body','')
      if pl.get('origin_nick')==nick: continue
      writer.write((f":{ar.get('username','user')}!{ar.get('username','user')}@huddle PRIVMSG {cn} :{body}\r\n").encode())
     except: pass
 async def reg():
  nonlocal registered
  if not registered and username and nick and not passed:
   await reply('464 '+nick+' :Password required'); return
  if not registered and passed and username and nick:
   if nick.lower() in clients and clients[nick.lower()] is not writer:
    await reply('433 * '+nick+' :Nickname is already in use'); return
   clients[nick.lower()]=writer;registered=True
   writer.write((f':huddle 001 {nick} :Welcome to the Huddle IRC gateway {nick}!{username}@huddle\r\n:huddle 002 {nick} :Your host is huddle\r\n:huddle 003 {nick} :This server was created today\r\n:huddle 004 {nick} huddle huddle-1.0 o nt\r\n:huddle 005 {nick} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server\r\n:huddle 422 {nick} :MOTD File is missing\r\n').encode())
 try:
  bt=asyncio.create_task(bridge())
  while not reader.at_eof():
   raw=await reader.readline()
   if not raw:break
   line=raw.decode(errors='replace').rstrip('\r\n')
   if not line:continue
   parts=line.split(' ',1)
   if parts[0].startswith(':') and len(parts)>1: parts=parts[1].split(' ',1)
   cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
   vals=rest.split()
   if cmd=='PASS':
    if registered: await reply('462 '+nick+' :You may not reregister')
    elif not vals: await reply('461 * PASS :Not enough parameters')
    else:
     valid=token_user(vals[0])
     if not valid: await reply('464 * :Password incorrect')
     else: user=valid; passed=True
     await reg()
   elif cmd=='NICK':
    if not vals: await reply('431 * :No nickname given')
    elif not re.fullmatch(r'[A-Za-z0-9_\\\-`\[\]\^\{\}\|]{1,30}',vals[0]): await reply('432 * '+vals[0]+' :Erroneous nickname')
    elif vals[0].lower() in clients: await reply('433 '+(nick or '*')+' '+vals[0]+' :Nickname is already in use')
    else:
     oldnick=nick; nick=vals[0]
     if registered:
      clients.pop(oldnick.lower(),None); clients[nick.lower()]=writer
      writer.write((f':{oldnick}!{username}@huddle NICK :{nick}\r\n').encode())
     else: await reg()
   elif cmd=='USER':
    if registered: await reply('462 '+nick+' :You may not reregister')
    elif not vals: await reply('461 * USER :Not enough parameters')
    else: username=vals[0]; await reg()
   elif cmd=='PING':
    z=rest
    if z.startswith(':'): z=z[1:]
    tok=z.split(' ',1)[0] if not z.startswith(':') else z[1:]
    if rest.startswith(':'): tok=rest[1:]
    writer.write((':huddle PONG huddle :'+tok+'\r\n').encode())
   elif cmd=='PONG':pass
   elif cmd=='QUIT':break
   elif cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):
    await reply('421 '+(nick or '*')+' '+cmd+' :Unknown command')
   elif not registered: await reply('451 '+(nick or '*')+' :You have not registered')
   elif cmd in ('JOIN','TOPIC','MODE') and not vals: await reply('461 '+nick+' '+cmd+' :Not enough parameters')
   else:
    if cmd=='PRIVMSG':
     target,body=(rest.split(' :',1)+[''])[:2] if ' :' in rest else (rest.split(' ',1)+[''])[:2]
     if not target.startswith('#'):
      await reply('401 '+nick+' '+target+' :No such nick'); continue
     if target not in IRC_JOINED:
      await reply('404 '+nick+' '+target+' :No such channel'); continue
     if not body.strip(): await reply('461 '+nick+' PRIVMSG :Not enough parameters'); continue
     slug,name=target[1:].split('/',1); cc=sqlite3.connect(DB);cc.row_factory=sqlite3.Row
     rr=cc.execute('select c.*,w.id wid from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,name)).fetchone()
     ur=cc.execute('select id from users where username=?',(user,)).fetchone()
     if not rr or not ur: cc.close(); await reply('403 '+nick+' '+target+' :No such channel'); continue
     cur=cc.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,datetime("now"))',(rr['id'],ur['id'],body)); mid=cur.lastrowid
     core.resolve_mentions(cc,mid,body,ur['id'],rr['id'])
     eid=cc.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(rr['id'],)).fetchone()[0]
     cc.execute('update messages set event_id=? where id=?',(eid,mid))
     row=cc.execute('select * from messages where id=?',(mid,)).fetchone()
     m={'id':mid,'channel_id':rr['id'],'author_id':ur['id'],'body':body,'parent_id':None,'reply_count':0,'created_at':row['created_at'],'edited_at':None,'files':[],'reactions':[],'mentions':[x[0] for x in cc.execute('select user_id from mentions where message_id=? order by rowid',(mid,))]}
     ar=cc.execute('select id,username,display_name,timezone,avatar_url,status_text,status_emoji from users where id=?',(ur['id'],)).fetchone()
     m['author']=dict(ar)
     pl={'type':'message.created','event_id':eid,'channel_id':rr['id'],'message':m,'origin_nick':nick,'origin_user':username}
     cc.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(rr['id'],eid,'message.created',__import__('json').dumps(pl)));cc.commit();cc.close()
    elif cmd=='WHO': await reply('315 '+nick+' '+vals[0]+' :End of /WHO list')
    elif cmd=='LIST':
     await reply('321 '+nick+' Channel :Users Name')
     cc=sqlite3.connect(DB); cc.row_factory=sqlite3.Row
     for rr in cc.execute('select w.slug,c.name,c.topic,c.id from channels c join workspaces w on w.id=c.workspace_id where c.is_archived=0 and c.is_dm=0'):
      count=cc.execute('select count(*) from channel_members where channel_id=?',(rr['id'],)).fetchone()[0]
      await reply('322 '+nick+' #'+rr['slug']+'/'+rr['name']+' '+str(count)+' :'+(rr['topic'] or ''))
     cc.close(); await reply('323 '+nick+' :End of /LIST')
    elif cmd=='NAMES':
     cn=vals[0] if vals else '*'
     if cn in IRC_JOINED: await reply('353 '+nick+' = '+cn+' :'+ ' '.join(IRC_JOINED[cn]))
     await reply('366 '+nick+' '+cn+' :End of /NAMES list')
    elif cmd=='MODE':
     if vals[0].startswith('#') and vals[0] not in IRC_JOINED: await reply('403 '+nick+' '+vals[0]+' :No such channel')
     else: await reply('221 '+nick+' +i' if not vals[0].startswith('#') else '324 '+nick+' '+vals[0]+' +nt')
    elif cmd=='TOPIC':
     cn=vals[0]
     if cn in IRC_JOINED:
      cc=sqlite3.connect(DB);cc.row_factory=sqlite3.Row
      rr=cc.execute('select c.topic from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(cn[1:].split('/',1)[0],cn[1:].split('/',1)[1] if '/' in cn else '')).fetchone();cc.close()
      if rr and rr['topic']: await reply('332 '+nick+' '+cn+' :'+rr['topic'])
      else: await reply('331 '+nick+' '+cn+' :No topic is set')
     else: await reply('403 '+nick+' '+cn+' :No such channel')
    elif cmd=='JOIN':
     for chan in vals[0].split(','):
      if not (chan.startswith('#') and '/' in chan):
       await reply('403 '+nick+' '+chan+' :No such channel'); continue
      slug,name=chan[1:].split('/',1)
      cc=sqlite3.connect(DB); cc.row_factory=sqlite3.Row
      rr=cc.execute('select c.*,w.slug,w.join_mode from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,name)).fetchone()
      ur=cc.execute('select id from users where username=?',(user,)).fetchone() if user else None
      if not rr or not ur or rr['is_archived'] or (rr['is_private'] and not cc.execute('select 1 from channel_members where channel_id=? and user_id=?',(rr['id'],ur['id'])).fetchone()):
       cc.close(); await reply('403 '+nick+' '+chan+' :No such channel'); continue
      cm=cc.execute('select 1 from channel_members where channel_id=? and user_id=?',(rr['id'],ur['id'])).fetchone()
      if not cm:
       if rr['join_mode']!='open':
        cc.close(); await reply('403 '+nick+' '+chan+' :No such channel'); continue
       cc.execute('insert or ignore into members(workspace_id,user_id,role,joined_at) values(?,?,?,datetime("now"))',(rr['workspace_id'],ur['id'],'member'))
       cc.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,datetime("now"))',(rr['id'],ur['id']))
       eid=cc.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(rr['id'],)).fetchone()[0]
       payload=__import__('json').dumps({'type':'member.joined','event_id':eid,'channel_id':rr['id'],'user_id':ur['id']})
       cc.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(rr['id'],eid,'member.joined',payload));cc.commit()
      bridge_seen[chan]=cc.execute('select coalesce(max(event_id),0) from events where channel_id=?',(rr['id'],)).fetchone()[0]
      cc.close()
      IRC_JOINED.setdefault(chan,[])
      if nick not in IRC_JOINED[chan]: IRC_JOINED[chan].append(nick)
      writer.write((f':{nick}!{username}@huddle JOIN {chan}\r\n').encode())
      await reply('353 '+nick+' = '+chan+' :'+ ' '.join(IRC_JOINED[chan]))
      await reply('366 '+nick+' '+chan+' :End of /NAMES list')
    else: await reply('403 '+nick+' '+vals[0]+' :No such channel')
 finally:
  bridge_stop=True
  if 'bt' in locals(): bt.cancel()
  if nick: clients.pop(nick.lower(),None)
  for chan in list(IRC_JOINED):
   if nick in IRC_JOINED[chan]: IRC_JOINED[chan].remove(nick)
   if not IRC_JOINED[chan]: del IRC_JOINED[chan]
  writer.close()
  try:await writer.wait_closed()
  except:pass
async def main():
 s=await asyncio.start_server(client,'0.0.0.0',6667)
 async with s: await s.serve_forever()
asyncio.run(main())

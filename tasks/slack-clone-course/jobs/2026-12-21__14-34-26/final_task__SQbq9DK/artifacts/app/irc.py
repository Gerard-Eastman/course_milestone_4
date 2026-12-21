import asyncio,os,json,sqlite3
from core import db,now
IRC_USERS={}
CLIENTS=set()
EVENT_CURSOR=0
def find_user(tok):
 c=db();r=c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(tok,)).fetchone();return r
def channels_for(uid):
 c=db();return c.execute('select ch.* from channels ch join channel_members cm on cm.channel_id=ch.id where cm.user_id=? and ch.is_dm=0',(uid,)).fetchall()
def ch_by_name(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,cn=name[1:].split('/',1);c=db();return c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,cn)).fetchone()
async def irc_client(reader,writer):
 state={'user':None,'nick':None,'joined':set()};CLIENTS.add(writer)
 async def send(x): writer.write((x+'\r\n').encode());await writer.drain()
 try:
  while not reader.at_eof():
   line=(await reader.readline()).decode(errors='replace').strip('\r\n')
   if not line:continue
   parts=line.split(' ',2);cmd=parts[0].upper();arg=parts[1] if len(parts)>1 else '';rest=parts[2] if len(parts)>2 else ''
   if cmd=='PASS':
    u=find_user(arg)
    if not u:await send(':huddle 464 * :Password incorrect')
    else:state['user']=u
   elif cmd=='NICK':
    nick=arg.lstrip(':')
    if any(v.get('nick')==nick for v in IRC_USERS.values()):await send(f':huddle 433 * {nick} :Nickname is already in use')
    else:state['nick']=nick
   elif cmd=='USER':
    if state['user'] and state['nick'] and writer not in IRC_USERS:
     IRC_USERS[writer]=state
     n=state['nick'];await send(f':huddle 001 {n} :Welcome to Huddle');await send(f':huddle 002 {n} :Your host is huddle');await send(f':huddle 003 {n} :This server was created now');await send(f':huddle 004 {n} huddle 1.0 o o');await send(f':huddle 005 {n} NETWORK=Huddle :are supported');await send(f':huddle 422 {n} :MOTD File is missing')
   elif cmd=='PING':await send('PONG :'+(rest.lstrip(':') or arg))
   elif cmd=='JOIN':
    q=ch_by_name(arg)
    if not q:await send(f':huddle 403 {state.get("nick","*")} {arg} :No such channel');continue
    if q['is_private'] and not db().execute('select 1 from channel_members where channel_id=? and user_id=?',(q['id'],state['user']['id'])).fetchone(): await send(f':huddle 403 {state.get("nick","*")} {arg} :No such channel'); continue
    state['joined'].add(q['id']);n=state['nick'];prefix=f':{n}!{state["user"]["username"]}@huddle'
    await send(f'{prefix} JOIN {arg}')
    c=db();names=[x['username'] for x in c.execute('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(q['id'],)).fetchall()]
    await send(f':huddle 353 {n} = {arg} :{" ".join(names)}');await send(f':huddle 366 {n} {arg} :End of /NAMES list')
   elif cmd=='NAMES':
    q=ch_by_name(arg)
    if q:
     n=state.get('nick','*');c=db();names=[x['username'] for x in c.execute('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(q['id'],)).fetchall()]
     await send(f':huddle 353 {n} = {arg} :{" ".join(names)}');await send(f':huddle 366 {n} {arg} :End of /NAMES list')
   elif cmd=='PRIVMSG':
    q=ch_by_name(arg);body=rest.lstrip(':')
    if q and state.get('user'):
     c=db();x=c.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(q['id'],state['user']['id'],body,now()));mid=x.lastrowid
     ev=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(q['id'],)).fetchone()[0];payload={'message_id':mid,'body':body,'author_id':state['user']['id']}
     c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?,?)',(q['id'],ev,'message.created',json.dumps(payload)))
     for w,v in list(IRC_USERS.items()):
      if q['id'] in v.get('joined',set()):w.write((f':{state["nick"]}!{state["user"]["username"]}@huddle PRIVMSG {arg} :{body}\r\n').encode());await w.drain()
   elif cmd=='QUIT':break
   elif cmd in ('WHO','LIST','TOPIC','MODE'):continue
   else:await send(f':huddle 421 {state.get("nick","*")} {cmd} :Unknown command')
 finally:
  IRC_USERS.pop(writer,None);CLIENTS.discard(writer);writer.close();await writer.wait_closed()
async def event_bridge():
 global EVENT_CURSOR
 while True:
  try:
   c=db()
   rows=c.execute("select seq,channel_id,event_id,payload from events where seq>? and kind='message.created' order by seq",(EVENT_CURSOR,)).fetchall()
   for e in rows:
    EVENT_CURSOR=e['seq']
    try:
     p=json.loads(e['payload']); body=p.get('message',{}).get('body',p.get('body','')); uid=p.get('message',{}).get('author_id',p.get('author_id'))
     q=c.execute('select ch.name,w.slug,u.username from channels ch join workspaces w on w.id=ch.workspace_id join users u on u.id=? where ch.id=?',(uid,e['channel_id'])).fetchone()
     if not q:continue
     target=f'#{q["slug"]}/{q["name"]}'
     for w,v in list(IRC_USERS.items()):
      if e['channel_id'] in v.get('joined',set()):
       line=f':{q["username"]}!{q["username"]}@huddle PRIVMSG {target} :{body}\r\n'
       w.write(line.encode()); await w.drain()
    except Exception: pass
  except Exception: pass
  await asyncio.sleep(.05)
async def main():
 server=await asyncio.start_server(irc_client,'0.0.0.0',6667)
 bridge=asyncio.create_task(event_bridge())
 try:
  async with server:await server.serve_forever()
 finally: bridge.cancel()
if __name__=='__main__':asyncio.run(main())

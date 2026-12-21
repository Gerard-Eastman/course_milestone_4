import os, json, hashlib, secrets, asyncio, traceback
from aiohttp import web
import core
routes=web.RouteTableDef()
def out(data,status=200): return web.json_response(data,status=status)
def auth(req):
 h=req.headers.get('Authorization','')
 tok=(h[7:] if h.lower().startswith('bearer ') and h[7:] else req.query.get('token',''))
 if not tok: core.fail(401,'unauthorized')
 r=core.db().execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone()
 if not r: core.fail(401,'unauthorized')
 return r
@routes.get('/api/health')
async def health(req): return out({'status':'ok','node_id':int(os.getenv('NODE_ID','0'))})
@routes.post('/api/auth/register')
async def register(req):
 b=core.parse_body(await req.read()); u=b.get('username'); p=b.get('password')
 if not isinstance(u,str) or not isinstance(p,str) or not __import__('re').fullmatch(r'[A-Za-z0-9_]{1,64}',u) or len(p)<8: core.fail(400,'invalid registration')
 with core.tx() as c:
  salt=secrets.token_bytes(16); h=hashlib.pbkdf2_hmac('sha256',p.encode(),salt,120000)
  cur=c.execute('insert into users(username,display_name,password_salt,password_hash,created_at) values(?,?,?,?,?)',(u,b.get('display_name') or u,salt,h,core.now()))
  uid=cur.lastrowid; tok=secrets.token_urlsafe(24); c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(tok,uid,core.now()))
 r=core.db().execute('select * from users where id=?',(uid,)).fetchone()
 return out({'user':core.user_obj(r),'token':tok},201)
@routes.post('/api/auth/login')
async def login(req):
 b=core.parse_body(await req.read())
 if not isinstance(b.get('username'),str) or not isinstance(b.get('password'),str): core.fail(400,'invalid login')
 with core.tx() as c:
  r=c.execute('select * from users where username=?',(b.get('username'),)).fetchone()
  if not r or not isinstance(b.get('password'),str) or hashlib.pbkdf2_hmac('sha256',b['password'].encode(),r['password_salt'],120000)!=r['password_hash']: core.fail(401,'invalid credentials')
  tok=secrets.token_urlsafe(24);c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(tok,r['id'],core.now()))
 return out({'user':core.user_obj(r),'token':tok})
@routes.get('/api/auth/me')
async def me(req): return out({'user':core.user_obj(auth(req))})
WS_CLIENTS=[]
@routes.get('/api/ws')
async def ws_handler(req):
 user=auth(req); core.ONLINE_USERS.add(user['id']); core.db().execute('insert or replace into ws_presence(user_id,node_id,updated_at) values(?,?,?)',(user['id'],int(os.getenv('NODE_ID','0')),core.now())); ws=web.WebSocketResponse(); await ws.prepare(req)
 subscriptions={}; stopped=False
 async def broadcaster():
  sent={}
  global_sent=0
  while not stopped:
   await asyncio.sleep(.08)
   global_sent_row=core.db().execute('select coalesce(max(event_id),0) n from events where channel_id=0').fetchone()
   if global_sent_row and global_sent_row['n']>global_sent:
    for rr in core.db().execute('select payload from events where channel_id=0 and event_id>? order by event_id',(global_sent,)).fetchall():
     try: await ws.send_json(json.loads(rr['payload']))
     except: pass
    global_sent=global_sent_row['n']
   for cid in list(subscriptions):
    last=sent.get(cid,subscriptions[cid])
    rows=core.db().execute('select payload,event_id from events where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall()
    for r in rows:
     try: await ws.send_json(json.loads(r['payload'])); sent[cid]=r['event_id']
     except: return
 try:
  task=asyncio.create_task(broadcaster())
  async for msg in ws:
   if msg.type!=web.WSMsgType.TEXT: continue
   try:x=json.loads(msg.data)
   except:
    await ws.send_json({'type':'error','error':'invalid json'}); continue
   if not isinstance(x,dict):
    await ws.send_json({'type':'error','error':'invalid frame'}); continue
   typ=x.get('type'); cid=core.as_id(x.get('channel_id'))
   if typ in ('subscribe','resume'):
    if cid is None:
     await ws.send_json({'type':'error','error':'invalid channel_id'}); continue
    ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
    allowed=bool(ch) and (not ch['is_private'] or core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,user['id'])).fetchone())
    if not allowed:
     await ws.send_json({'type':'error','channel_id':cid,'error':'forbidden'}); continue
    if typ=='subscribe':
     subscriptions[cid]=0; await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':core.head(cid)})
    else:
     since=x.get('since_event_id',0)
     if not isinstance(since,int): since=0
     if since<0:
      await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':1})
      since=0
     rows=core.db().execute('select payload from events where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall()
     for r in rows: await ws.send_json(json.loads(r['payload']))
     subscriptions[cid]=core.head(cid); await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':core.head(cid)})
   elif typ=='ping': await ws.send_json({'type':'pong'})
   elif typ not in ('subscribe','resume'): await ws.send_json({'type':'error','error':'invalid frame'})
 finally:
  core.ONLINE_USERS.discard(user['id']); core.db().execute('delete from ws_presence where user_id=?',(user['id'],))
  stopped=True
  if 'task' in locals(): task.cancel()
 return ws
@routes.get('/api/workspaces')
async def workspaces(req):
 u=auth(req); rows=core.db().execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
 return out({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.post('/api/workspaces')
async def create_ws(req):
 u=auth(req);b=core.parse_body(await req.read())
 if not isinstance(b.get('slug'),str) or not __import__('re').fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')) or not isinstance(b.get('name'),str) or not b['name'].strip() or b.get('join_mode') not in (None,'open','invite_only'): core.fail(400,'invalid workspace')
 with core.tx() as c:
  cur=c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(b['slug'],b['name'],u['id'],b.get('join_mode') or 'open',core.now())); wid=cur.lastrowid
  c.execute('insert into members values(?,?,?,?)',(wid,u['id'],'owner',core.now()))
  cur=c.execute('insert into channels(workspace_id,name,created_by,created_at) values(?,?,?,?)',(wid,'general',u['id'],core.now())); cid=cur.lastrowid;c.execute('insert into channel_members values(?,?,?)',(cid,u['id'],core.now()))
 w=core.db().execute('select * from workspaces where id=?',(wid,)).fetchone();ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 return out({'workspace':core.ws_obj(w),'general_channel':core.channel_obj(ch)},201)
@routes.get('/api/workspaces/{slug}')
async def ws_detail(req):
 u=auth(req);w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 role=core.role_of(u['id'],w['id'])
 if role is None and w['join_mode']=='invite_only': core.fail(403,'forbidden')
 inc_arch=req.query.get('include_archived','').lower() in ('1','true')
 inc_priv=req.query.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
 rows=core.db().execute('select * from channels where workspace_id=? and is_dm=0 order by id',(w['id'],)).fetchall()
 visible=[]
 for x in rows:
  if x['is_archived'] and not inc_arch: continue
  cm=core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],u['id'])).fetchone()
  if x['is_private'] and not (cm or inc_priv): continue
  if role is None and x['is_private']: continue
  visible.append(core.channel_obj(x))
 return out({'workspace':core.ws_obj(w),'channels':visible,'read_state':[core.read_state(u['id'],x['id']) for x in rows if (not x['is_archived'] or inc_arch) and (not x['is_private'] or core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],u['id'])).fetchone() or inc_priv)]})

@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
 u=auth(req);b=core.parse_body(await req.read());w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 role=core.role_of(u['id'],w['id'])
 if role not in ('owner','admin','member'): core.fail(403,'forbidden')
 if b.get('is_private') is not None and not isinstance(b.get('is_private'),bool): core.fail(400,'invalid private flag')
 if b.get('is_private') and role not in ('owner','admin'): core.fail(403,'forbidden')
 topic=b.get('topic')
 if topic is None: topic=''
 if not isinstance(topic,str) or len(topic)>250: core.fail(400,'invalid topic')
 if not isinstance(b.get('name'),str) or not __import__('re').fullmatch(r'[a-z0-9-]{1,32}',b['name']): core.fail(400,'invalid channel')
 if core.db().execute('select 1 from channels where workspace_id=? and name=?',(w['id'],b['name'])).fetchone(): core.fail(409,'duplicate channel')
 with core.tx() as c:
  cur=c.execute('insert into channels(workspace_id,name,is_private,topic,created_by,created_at) values(?,?,?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),topic,u['id'],core.now()));cid=cur.lastrowid;c.execute('insert into channel_members values(?,?,?)',(cid,u['id'],core.now()))
 return out({'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(cid,)).fetchone())},201)
def page_args(req,kind):
 lim=req.query.get('limit','')
 if lim=='': n=50
 elif not lim.isdigit() or not 1<=int(lim)<=200: core.fail(400,'invalid limit')
 else:n=int(lim)
 cur=core.dec_cursor(req.query.get('cursor'),kind) if req.query.get('cursor') else None
 return n,cur
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def messages(req):
 u=auth(req);cid=int(req.match_info['id'])
 if not core.db().execute('select 1 from channels where id=?',(cid,)).fetchone(): raise web.HTTPNotFound()
 if not core.can_access(u['id'],cid): core.fail(403,'forbidden')
 n,cur=page_args(req,'messages')
 q='select * from messages where channel_id=? and deleted=0 and parent_id is null'
 args=[cid]
 if cur:q+=' and id<?';args.append(cur)
 q+=' order by id desc limit ?';args.append(n+1)
 rs=core.db().execute(q,args).fetchall(); more=len(rs)>n;rs=rs[:n]
 return out({'messages':[core.message_obj(x) for x in rs],'next_cursor':core.enc_cursor('messages',rs[-1]['id']) if more else None})
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(req):
 u=auth(req);cid=int(req.match_info['id']); ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 b=core.parse_body(await req.read()); body=b.get('body')
 if ch['is_archived'] and (not isinstance(body,str) or body.strip() not in ('/unarchive','/unarchive ')): core.fail(423,'channel archived')
 if not core.can_access(u['id'],cid): core.fail(403,'forbidden')
 if isinstance(body,str) and body.startswith('/shrug') and not body.startswith('//'):
  body=(body[6:].strip()+' ' if body[6:].strip() else '')+'¯\\_(ツ)_/¯'
 elif isinstance(body,str) and body.startswith('/') and not body.startswith('//'):
  cmd=body.split()[0]
  if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'): core.fail(400,'unknown command')
  if cmd=='/invite':
   parts=body.split()
   if len(parts)!=2 or not parts[1].startswith('@'): core.fail(400,'invalid invite')
   target=core.db().execute('select * from users where username=?',(parts[1][1:],)).fetchone()
   if not target: core.fail(400,'unknown user')
   chm=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
   if core.role_of(target['id'],chm['workspace_id']) is None: core.fail(400,'user is not a workspace member')
   with core.tx() as c:
    cur=c.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,target['id'],core.now()))
    if cur.rowcount: core.emit(c,cid,'member.joined',{'user_id':target['id'],'user':core.user_obj(target)})
   return out({'message':None,'channel':core.channel_obj(chm),'invited_user':core.user_obj(target)},201)
  if cmd in ('/archive','/unarchive'):
   w=core.db().execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if u['id']!=w['owner_id']: core.fail(403,'forbidden')
   val=1 if cmd=='/archive' else 0
   with core.tx() as c:
    changed=ch['is_archived'] != val
    c.execute('update channels set is_archived=? where id=?',(val,cid))
    chx=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if changed: core.emit(c,cid,'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_obj(chx)})
   ch2=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
   return out({'message':None,'channel':core.channel_obj(ch2)},201)
  if cmd=='/topic':
   if not core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id'])).fetchone(): core.fail(403,'forbidden')
   topic=body[len('/topic'):].strip()
   if len(topic)>250: core.fail(400,'invalid topic')
   with core.tx() as c:
    c.execute('update channels set topic=? where id=?',(topic,cid))
    chx=c.execute('select * from channels where id=?',(cid,)).fetchone()
    core.emit(c,cid,'channel.updated',{'channel':core.channel_obj(chx)})
   ch2=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
   return out({'message':None,'channel':core.channel_obj(ch2)},201)
  if cmd=='/me' and body.strip() in ('/me','/me '): core.fail(400,'/me requires text')
 file_ids=b.get('file_ids',[])
 if file_ids is None: file_ids=[]
 if not isinstance(file_ids,list) or any(not isinstance(x,(str,int)) or isinstance(x,bool) for x in file_ids): core.fail(400,'invalid files')
 file_ids=[str(x) for x in file_ids]
 if len(set(file_ids)) != len(file_ids): core.fail(400,'duplicate files')
 for fid in file_ids:
  if not core.db().execute('select 1 from uploads where id=? and uploader_id=?',(fid,u['id'])).fetchone(): core.fail(400,'invalid files')
  if core.db().execute('select 1 from message_files where file_id=?',(fid,)).fetchone(): core.fail(400,'file already attached')
 if not isinstance(body,str) or not body.strip(): core.fail(400,'empty body')
 parent=b.get('parent_id')
 if parent is not None:
  pid=core.as_id(parent)
  if pid is None: core.fail(400,'invalid parent')
  pr=core.db().execute('select * from messages where id=?',(pid,)).fetchone()
  if not pr or pr['deleted']: raise web.HTTPNotFound()
  if pr['channel_id']!=cid: core.fail(400,'parent channel')
 else: pid=None
 with core.tx() as c:
  cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,pid,core.now()));mid=cur.lastrowid
  for fid in file_ids: c.execute('insert into message_files(message_id,file_id) values(?,?)',(mid,str(fid)))
  msg=core.message_obj(c.execute('select * from messages where id=?',(mid,)).fetchone())
  kind='message.reply' if pid else 'message.created'
  eid,_=core.emit(c,cid,kind,{'message':msg,**({'parent_id':pid} if pid else {})})
  c.execute('update messages set event_id=? where id=?',(eid,mid))
  core.resolve_mentions(c,mid,body,u['id'],cid)
 return out({'message':core.message_obj(core.db().execute('select * from messages where id=?',(mid,)).fetchone())},201)
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
 u=auth(req);pid=int(req.match_info['id']);pr=core.db().execute('select * from messages where id=?',(pid,)).fetchone()
 if not pr or pr['deleted']: raise web.HTTPNotFound()
 if not core.can_access(u['id'],pr['channel_id']): core.fail(403,'forbidden')
 n,cur=page_args(req,'replies'); q='select * from messages where parent_id=? and deleted=0';args=[pid]
 if cur:q+=' and id>?';args.append(cur)
 q+=' order by id asc limit ?';args.append(n+1);rs=core.db().execute(q,args).fetchall();more=len(rs)>n;rs=rs[:n]
 return out({'replies':[core.message_obj(x) for x in rs],'next_cursor':core.enc_cursor('replies',rs[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit_message(req):
 u=auth(req);mid=int(req.match_info['id']);m=core.db().execute('select * from messages where id=?',(mid,)).fetchone()
 if not m: raise web.HTTPNotFound()
 if m['deleted']: core.fail(409,'deleted')
 ch=core.db().execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if ch['is_archived']: core.fail(423,'channel archived')
 if m['author_id']!=u['id']: core.fail(403,'forbidden')
 b=core.parse_body(await req.read())
 if not isinstance(b.get('body'),str) or not b['body'].strip(): core.fail(400,'empty body')
 with core.tx() as c:
  c.execute('delete from mentions where message_id=?',(mid,));core.resolve_mentions(c,mid,b['body'],u['id'],m['channel_id']);c.execute('update messages set body=?,edited_at=? where id=?',(b['body'],core.now(),mid));mm=c.execute('select * from messages where id=?',(mid,)).fetchone();core.emit(c,m['channel_id'],'message.updated',{'message':core.message_obj(mm)})
 return out({'message':core.message_obj(core.db().execute('select * from messages where id=?',(mid,)).fetchone())})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete_message(req):
 u=auth(req);mid=int(req.match_info['id']);m=core.db().execute('select * from messages where id=?',(mid,)).fetchone()
 if not m: raise web.HTTPNotFound()
 ch=core.db().execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if ch['is_archived']: core.fail(423,'channel archived')
 w=core.db().execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
 if m['author_id']!=u['id'] and u['id']!=w['owner_id']: core.fail(403,'forbidden')
 if not m['deleted']:
  with core.tx() as c:c.execute('update messages set deleted=1 where id=?',(mid,));core.emit(c,m['channel_id'],'message.deleted',{'message_id':mid,'parent_id':m['parent_id'],'message':{'id':mid,'channel_id':m['channel_id'],'parent_id':m['parent_id']}})
 return out({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
 u=auth(req);mid=int(req.match_info['id']);m=core.db().execute('select * from messages where id=?',(mid,)).fetchone()
 if not m or m['deleted']: raise web.HTTPNotFound()
 ch=core.db().execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if ch['is_archived']: core.fail(423,'channel archived')
 if not core.can_access(u['id'],m['channel_id']): core.fail(403,'forbidden')
 e=core.parse_body(await req.read()).get('emoji')
 if not isinstance(e,str) or not e: core.fail(400,'invalid emoji')
 with core.tx() as c:
  cur=c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(mid,u['id'],e))
  if cur.rowcount: core.emit(c,m['channel_id'],'reaction.added',{'message_id':mid,'emoji':e,'user_id':u['id'],'reactions':core.message_obj(c.execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
 return out({'reactions':core.message_obj(core.db().execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
 u=auth(req);mid=int(req.match_info['id']);m=core.db().execute('select * from messages where id=?',(mid,)).fetchone()
 if not m or m['deleted']: raise web.HTTPNotFound()
 ch=core.db().execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if ch['is_archived']: core.fail(423,'channel archived')
 if not core.can_access(u['id'],m['channel_id']): core.fail(403,'forbidden')
 e=req.match_info['emoji']
 with core.tx() as c:
  cur=c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],e))
  if cur.rowcount: core.emit(c,m['channel_id'],'reaction.removed',{'message_id':mid,'emoji':e,'user_id':u['id'],'reactions':core.message_obj(c.execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
 return out({'reactions':core.message_obj(core.db().execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
@routes.get('/api/workspaces/{slug}/members')
async def list_members(req):
 u=auth(req); w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if core.role_of(u['id'],w['id']) is None: core.fail(403,'forbidden')
 rows=core.db().execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? order by m.user_id',(w['id'],)).fetchall()
 return out({'members':[{'user_id':r['user_id'],'role':r['role'],'username':r['username'],'display_name':r['display_name'],'user':core.user_obj(r)} for r in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch_workspace(req):
 u=auth(req);b=core.parse_body(await req.read());w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if core.role_of(u['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
 if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): core.fail(400,'invalid join mode')
 if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): core.fail(400,'invalid name')
 with core.tx() as c:
  if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
  if 'join_mode' in b:c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
 return out({'workspace':core.ws_obj(core.db().execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
@routes.patch('/api/workspaces/{slug}/members/{user_id:[0-9]+}')
async def patch_member(req):
 u=auth(req);b=core.parse_body(await req.read());w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 role=core.role_of(u['id'],w['id']); target=core.as_id(req.match_info['user_id'])
 if role not in ('owner','admin'): core.fail(403,'forbidden')
 if b.get('role') not in ('admin','member','guest'): core.fail(400,'invalid role')
 row=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
 if not row: raise web.HTTPNotFound()
 if row['role']=='owner': core.fail(403,'forbidden')
 if role=='admin' and row['role']=='admin' and target!=u['id']: core.fail(403,'forbidden')
 with core.tx() as c:c.execute('update members set role=? where workspace_id=? and user_id=?',(b['role'],w['id'],target))
 r=core.db().execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? and m.user_id=?',(w['id'],target)).fetchone()
 return out({'member':{'user_id':r['user_id'],'role':r['role'],'username':r['username'],'display_name':r['display_name'],'user':core.user_obj(r)}})
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join_channel(req):
 u=auth(req);cid=int(req.match_info['id']);ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 if ch['is_archived']: core.fail(423,'channel archived')
 cm=core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id'])).fetchone()
 role=core.role_of(u['id'],ch['workspace_id'])
 if ch['is_private']:
  if cm: return out({'channel':core.channel_obj(ch)})
  core.fail(403,'forbidden')
 if role is None:
  w=core.db().execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
  if w['join_mode']!='open': core.fail(403,'forbidden')
  with core.tx() as c:
   c.execute('insert or ignore into members values(?,?,?,?)',(w['id'],u['id'],'member',core.now()))
  role='member'
 if role=='guest': core.fail(403,'forbidden')
 if not cm:
  with core.tx() as c:
   c.execute('insert into channel_members values(?,?,?)',(cid,u['id'],core.now()))
   core.emit(c,cid,'member.joined',{'user_id':u['id'],'user':core.user_obj(u)})
 return out({'channel':core.channel_obj(ch)})


def inv_obj(r):
    exp=r['expires_at']
    if exp:
        import datetime
        exp=datetime.datetime.fromtimestamp(float(exp),datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':exp,'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
def inv_active(r):
    import time
    return not r['revoked'] and r['uses'] < r['max_uses'] and (not r['expires_at'] or time.time() < float(r['expires_at']))
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    u=auth(req); b=core.parse_body(await req.read())
    w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    if u['id']!=w['owner_id']: core.fail(403,'forbidden')
    raw_tid=b.get('new_owner_id')
    tid=core.as_id(raw_tid) if not isinstance(raw_tid,bool) else None
    if tid is None: core.fail(400,'invalid owner')
    target=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone()
    if not target or target['role']!='admin': core.fail(400,'target must be admin')
    with core.tx() as c:
        c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']))
        c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],tid))
        c.execute('update workspaces set owner_id=? where id=?',(tid,w['id']))
    nw=core.db().execute('select * from workspaces where id=?',(w['id'],)).fetchone()
    mr=core.db().execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? and m.user_id=?',(w['id'],tid)).fetchone()
    return out({'workspace':core.ws_obj(nw),'member':{'user_id':mr['user_id'],'role':mr['role'],'username':mr['username'],'display_name':mr['display_name'],'user':core.user_obj(mr)}})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    u=auth(req); b=core.parse_body(await req.read())
    w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    if core.role_of(u['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    for k in ('max_uses','expires_in_seconds'):
        if k in b and b[k] is not None and (not isinstance(b[k],int) or isinstance(b[k],bool) or (k=='max_uses' and b[k]<1)): core.fail(400,'invalid invitation')
    raw_iid=b.get('invited_user_id'); iid=core.as_id(raw_iid) if not isinstance(raw_iid,bool) else None
    if raw_iid is not None and iid is None: core.fail(400,'invalid target')
    name=b.get('invited_username')
    if name is not None and not isinstance(name,str): core.fail(400,'invalid target')
    byid=core.db().execute('select * from users where id=?',(iid,)).fetchone() if iid is not None else None
    byname=core.db().execute('select * from users where username=?',(name,)).fetchone() if name is not None else None
    if (iid is not None and not byid) or (name is not None and not byname): raise web.HTTPNotFound()
    if byid and byname and byid['id']!=byname['id']: core.fail(400,'different targets')
    target=(byid or byname)
    import time
    exp=None if b.get('expires_in_seconds') is None else str(time.time()+b['expires_in_seconds'])
    code=secrets.token_hex(8); maxuses=1 if target else (b.get('max_uses') or 1)
    with core.tx() as c:
        c.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) values(?,?,?,?,?,?,?,?)',(code,w['id'],u['id'],target['id'] if target else None,maxuses,0,exp,core.now()))
    return out({'invitation':inv_obj(core.db().execute('select * from invitations where code=?',(code,)).fetchone())},201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    u=auth(req);w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    if core.role_of(u['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    rows=core.db().execute('select * from invitations where workspace_id=?',(w['id'],)).fetchall()
    return out({'invitations':[inv_obj(x) for x in rows if inv_active(x)]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_inv(req):
    u=auth(req);w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    if core.role_of(u['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    r=core.db().execute('select * from invitations where code=? and workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: raise web.HTTPNotFound()
    with core.tx() as c:c.execute('update invitations set revoked=1 where code=?',(r['code'],))
    return out({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept_inv(req):
    u=auth(req);r=core.db().execute('select * from invitations where code=?',(req.match_info['code'],)).fetchone()
    if not r or not inv_active(r): raise web.HTTPNotFound()
    if r['invited_user_id'] is not None and r['invited_user_id']!=u['id']: core.fail(403,'forbidden')
    w=core.db().execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
    existing=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if existing:
        return out({'workspace':core.ws_obj(w),'member':{'user_id':u['id'],'role':existing['role'],'username':u['username'],'display_name':u['display_name'],'user':core.user_obj(u)}})
    with core.tx() as c:
        cur=c.execute('update invitations set uses=uses+1 where code=? and revoked=0 and uses<max_uses and (expires_at is null or CAST(expires_at AS REAL)>?)',(r['code'],__import__('time').time()))
        if cur.rowcount!=1: raise web.HTTPNotFound()
        c.execute('insert or ignore into members values(?,?,?,?)',(w['id'],u['id'],'member',core.now()))
    return out({'workspace':core.ws_obj(w),'member':{'user_id':u['id'],'role':'member','username':u['username'],'display_name':u['display_name'],'user':core.user_obj(u)}})


@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
 u=auth(req); cid=int(req.match_info['id']); ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 if ch['is_archived']: core.fail(423,'channel archived')
 b=core.parse_body(await req.read()); role=core.role_of(u['id'],ch['workspace_id'])
 cm=core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id'])).fetchone()
 if not cm and not (role=='owner'): core.fail(403,'forbidden')
 if 'topic' in b:
  if b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250: core.fail(400,'invalid topic')
  with core.tx() as c:
   c.execute('update channels set topic=? where id=?',(b['topic'],cid))
   core.emit(c,cid,'channel.updated',{'channel':core.channel_obj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
 return out({'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(cid,)).fetchone())})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave_channel(req):
 u=auth(req);cid=int(req.match_info['id']);ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 with core.tx() as c:
  cur=c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,u['id'],))
  if cur.rowcount: core.emit(c,cid,'member.left',{'user_id':u['id']})
 return out({'channel':core.channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
 u=auth(req);cid=int(req.match_info['id']);ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 if not core.can_access(u['id'],cid): core.fail(403,'forbidden')
 rows=core.db().execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=? order by u.id',(cid,)).fetchall()
 return out({'members':[core.user_obj(x) for x in rows]})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive_channel(req):
 return await archive_toggle(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive_channel(req):
 return await archive_toggle(req,False)
async def archive_toggle(req,val):
 u=auth(req);cid=int(req.match_info['id']);ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 if u['id']!=ch['workspace_id'] and False: pass
 w=core.db().execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
 if u['id']!=w['owner_id']: core.fail(403,'forbidden')
 with core.tx() as c:
  c.execute('update channels set is_archived=? where id=?',(int(val),cid))
  core.emit(c,cid,'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_obj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
 return out({'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(cid,)).fetchone())})


@routes.get('/api/search')
async def search(req):
 u=auth(req); q=req.query.get('q','').strip()
 if not q: core.fail(400,'missing query')
 wid=req.query.get('workspace_id')
 if wid is not None:
  wid=core.as_id(wid)
  if wid is None: core.fail(400,'invalid workspace')
  if core.role_of(u['id'],wid) is None:return out({'results':[],'next_cursor':None})
 n,cur=page_args(req,'search')
 rows=core.db().execute("select m.* from messages m join channels c on c.id=m.channel_id where m.deleted=0 and lower(m.body) like lower(?) escape '\\' order by m.id desc",('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',)).fetchall()
 rows=[r for r in rows if core.can_access(u['id'],r['channel_id']) and (wid is None or core.db().execute('select workspace_id from channels where id=?',(r['channel_id'],)).fetchone()['workspace_id']==wid)]
 if cur: rows=[r for r in rows if r['id']<cur]
 more=len(rows)>n; rows=rows[:n]
 return out({'results':[core.message_obj(x) for x in rows],'next_cursor':core.enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
 u=auth(req);mid=int(req.match_info['id']);m=core.db().execute('select * from messages where id=?',(mid,)).fetchone()
 if not m or m['deleted']: raise web.HTTPNotFound()
 ch=core.db().execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if ch['is_archived']: core.fail(423,'channel archived')
 if not core.can_access(u['id'],m['channel_id']): core.fail(403,'forbidden')
 r=core.db().execute('select * from pins where message_id=?',(mid,)).fetchone()
 if not r:
  with core.tx() as c:c.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(mid,m['channel_id'],u['id'],core.now()))
  r=core.db().execute('select * from pins where message_id=?',(mid,)).fetchone()
 return out({'pin':{'message_id':r['message_id'],'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
 u=auth(req);mid=int(req.match_info['id']);m=core.db().execute('select * from messages where id=?',(mid,)).fetchone()
 if not m or m['deleted']: raise web.HTTPNotFound()
 ch=core.db().execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
 if ch['is_archived']: core.fail(423,'channel archived')
 if not core.can_access(u['id'],m['channel_id']): core.fail(403,'forbidden')
 with core.tx() as c:c.execute('delete from pins where message_id=?',(mid,))
 return out({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def pins(req):
 u=auth(req);cid=int(req.match_info['id']);ch=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch: raise web.HTTPNotFound()
 if not core.can_access(u['id'],cid): core.fail(403,'forbidden')
 n,cur=page_args(req,'pins'); q='select p.*,m.* from pins p join messages m on m.id=p.message_id where p.channel_id=? and m.deleted=0';args=[cid]
 if cur:q+=' and p.id<?';args.append(cur)
 q+=' order by p.id desc limit ?';args.append(n+1)
 q=q.replace('select p.*,m.*','select p.id as pin_row_id,p.message_id,p.channel_id,p.pinned_by,p.pinned_at,m.id as id,m.channel_id as m_channel_id,m.author_id,m.body,m.parent_id,m.event_id,m.created_at,m.edited_at,m.deleted')
 rs=core.db().execute(q,args).fetchall();more=len(rs)>n;rs=rs[:n]
 return out({'pins':[{'message':core.message_obj(x),'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':core.enc_cursor('pins',rs[-1]['pin_row_id']) if more else None})
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
 u=auth(req);cid=int(req.match_info['id'])
 if not core.db().execute('select 1 from channels where id=?',(cid,)).fetchone(): raise web.HTTPNotFound()
 if not core.can_access(u['id'],cid): core.fail(403,'forbidden')
 return out({'read_state':core.read_state(u['id'],cid)})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
 u=auth(req);cid=int(req.match_info['id'])
 if not core.db().execute('select 1 from channels where id=?',(cid,)).fetchone(): raise web.HTTPNotFound()
 if not core.can_access(u['id'],cid): core.fail(403,'forbidden')
 b=core.parse_body(await req.read()); n=b.get('last_read_event_id')
 if not isinstance(n,int) or isinstance(n,bool) or n<0: core.fail(400,'invalid read state')
 old=core.db().execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
 if not old:
  with core.tx() as c:c.execute('insert into read_state values(?,?,?)',(u['id'],cid,n))
 elif n>old['last_read_event_id']:
  with core.tx() as c:c.execute('update read_state set last_read_event_id=? where user_id=? and channel_id=?',(n,u['id'],cid))
 return out({'read_state':core.read_state(u['id'],cid)})


@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    auth(req); uid=int(req.match_info['id'])
    r=core.db().execute('select * from users where id=?',(uid,)).fetchone()
    if not r: raise web.HTTPNotFound()
    return out({'user':core.user_obj(r)})
@routes.patch('/api/users/me')
async def patch_me(req):
    u=auth(req); b=core.parse_body(await req.read())
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    for k in b:
        if k not in allowed: continue
        if not isinstance(b[k],str): core.fail(400,'invalid profile')
        limits={'display_name':80,'status_text':100,'status_emoji':64,'avatar_url':500}
        if k=='display_name' and not b[k].strip(): core.fail(400,'invalid profile')
        if len(b[k])>limits.get(k,250): core.fail(400,'invalid profile')
    if 'timezone' in b and b['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo'):
        core.fail(400,'invalid timezone')
    sets=[]; vals=[]
    for k in allowed:
        if k in b: sets.append(k+'=?'); vals.append(b[k])
    if sets:
        vals.append(u['id'])
        with core.tx() as c:
            c.execute('update users set '+','.join(sets)+' where id=?',vals)
            c.execute('insert into events(channel_id,event_id,kind,payload) values(0,(select coalesce(max(event_id),0)+1 from events where channel_id=0),?,?)',('user.updated',json.dumps({'type':'user.updated','user':core.user_obj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})))
    return out({'user':core.user_obj(core.db().execute('select * from users where id=?',(u['id'],)).fetchone())})


@routes.get('/api/workspaces/{slug}/groups')
async def groups(req):
 u=auth(req);w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if core.role_of(u['id'],w['id']) is None: core.fail(403,'forbidden')
 core.db().execute('create table if not exists groups (id integer primary key autoincrement,workspace_id integer,handle text,name text,creator_id integer,user_ids text,unique(workspace_id,handle))')
 rows=core.db().execute('select * from groups where workspace_id=? order by id',(w['id'],)).fetchall()
 return out({'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'] or '[]')} for r in rows]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
 u=auth(req);b=core.parse_body(await req.read());w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 if core.role_of(u['id'],w['id']) is None: core.fail(403,'forbidden')
 h=b.get('handle'); name=b.get('name')
 if not isinstance(h,str) or not __import__('re').fullmatch(r'[a-z][a-z0-9_-]{1,31}',h) or h in ('channel','here','okh') or (name is not None and (not isinstance(name,str) or not name.strip())): core.fail(400,'invalid group')
 if name is None: name=h
 ids=b.get('user_ids',[])
 if not isinstance(ids,list) or any(core.as_id(x) is None for x in ids): core.fail(400,'invalid members')
 ids=list(dict.fromkeys(core.as_id(x) for x in ids))
 if any(not core.db().execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],x)).fetchone() for x in ids): core.fail(400,'invalid members')
 core.db().execute('create table if not exists groups (id integer primary key autoincrement,workspace_id integer,handle text,name text,creator_id integer,user_ids text,unique(workspace_id,handle))')
 with core.tx() as c:c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],h,name,u['id'],json.dumps(list(dict.fromkeys(core.as_id(x) for x in ids)))))
 r=core.db().execute('select * from groups where workspace_id=? and handle=?',(w['id'],h)).fetchone()
 return out({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'])}},201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
 u=auth(req);b=core.parse_body(await req.read());w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 r=core.db().execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
 if not r: raise web.HTTPNotFound()
 if r['creator_id']!=u['id'] and u['id']!=w['owner_id']: core.fail(403,'forbidden')
 ids=b.get('user_ids',json.loads(r['user_ids'])); name=b.get('name',r['name'])
 if 'user_ids' in b and (not isinstance(b['user_ids'],list) or len(set(map(str,b['user_ids'])))!=len(b['user_ids'])): core.fail(400,'invalid members')
 if not isinstance(name,str) or not name.strip(): core.fail(400,'invalid group')
 if not isinstance(ids,list) or any(core.as_id(x) is None for x in ids): core.fail(400,'invalid members')
 ids=list(dict.fromkeys(core.as_id(x) for x in ids))
 if any(not core.db().execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],x)).fetchone() for x in ids): core.fail(400,'invalid members')
 with core.tx() as c:c.execute('update groups set name=?,user_ids=? where id=?',(name,json.dumps(list(dict.fromkeys(core.as_id(x) for x in ids))),r['id']))
 r=core.db().execute('select * from groups where id=?',(r['id'],)).fetchone()
 return out({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'])}})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
 u=auth(req);w=core.db().execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w: raise web.HTTPNotFound()
 r=core.db().execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
 if not r:return out({'deleted':True})
 if r['creator_id']!=u['id'] and u['id']!=w['owner_id']: core.fail(403,'forbidden')
 with core.tx() as c:c.execute('delete from groups where id=?',(r['id'],))
 return out({'deleted':True})

async def index(req):
 try:return web.Response(text=open('/app/static/index.html').read(),content_type='text/html')
 except:return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
@web.middleware
async def mw(req,handler):
 try:
  if req.path.startswith('/api/') and req.path not in ('/api/health','/api/auth/register','/api/auth/login'): req['user']=auth(req)
  resp=await handler(req)
  if req.path.startswith('/static/'):
   resp.headers['Cache-Control']='no-store'
  return resp
 except core.AppFail as e:return out({'error':e.msg},e.status)
 except web.HTTPException as e:return out({'error':e.reason},e.status)
 except __import__('sqlite3').IntegrityError:return out({'error':'conflict'},409)
 except Exception as e:
  traceback.print_exc();return out({'error':'internal: '+repr(e)},500)

@routes.post('/api/dms')
async def create_dm(req):
    u=auth(req); b=core.parse_body(await req.read()); other=core.as_id(b.get('user_id'))
    if other is None or other==u['id']: core.fail(400,'invalid user')
    target=core.db().execute('select * from users where id=?',(other,)).fetchone()
    if not target: raise web.HTTPNotFound()
    rows=core.db().execute('select c.id from channels c join channel_members a on a.channel_id=c.id and a.user_id=? join channel_members z on z.channel_id=c.id and z.user_id=? where c.is_dm=1',(u['id'],other)).fetchall()
    if rows:return out({'channel_id':rows[0]['id']})
    with core.tx() as c:
        wr=c.execute('select workspace_id from members where user_id=? order by workspace_id limit 1',(u['id'],)).fetchone()
        wid=wr[0] if wr else 0
        cur=c.execute('insert into channels(workspace_id,name,is_private,is_dm,created_by,created_at) values(?,?,?,?,?,?)',(wid,'dm:'+str(min(u['id'],other))+':'+str(max(u['id'],other)),1,1,u['id'],core.now()))
        cid=cur.lastrowid
        c.execute('insert into channel_members values(?,?,?)',(cid,u['id'],core.now()))
        c.execute('insert into channel_members values(?,?,?)',(cid,other,core.now()))
    return out({'channel_id':cid})

@routes.post('/api/files')
async def upload_file(req):
    u=auth(req)
    if req.content_length and req.content_length>12*1024*1024: core.fail(413,'file too large')
    try:
        data=await req.post()
        part=data.get('file')
        if part is None: core.fail(400,'file required')
        raw=part.file.read()
        if len(raw)>10*1024*1024: core.fail(413,'file too large')
        import pathlib
        fid=str(core.db().execute('select coalesce(max(cast(id as integer)),0)+1 n from uploads').fetchone()['n'])
        pathlib.Path('/app/data/files').mkdir(exist_ok=True)
        open('/app/data/files/'+fid,'wb').write(raw)
        with core.tx() as c:
            c.execute('create table if not exists uploads (id text primary key,uploader_id integer,filename text,content_type text,size integer,created_at text)')
            c.execute('insert into uploads values(?,?,?,?,?,?)',(fid,u['id'],part.filename or 'file',part.headers.get('Content-Type','application/octet-stream'),len(raw),core.now()))
        r=core.db().execute('select * from uploads where id=?',(fid,)).fetchone()
        fd=dict(r); fd['id']=int(fd['id']); return out({'file':fd},201)
    except core.AppFail: raise
    except MemoryError: core.fail(413,'file too large')
    except Exception as ex:
        if 'too large' in str(ex).lower(): core.fail(413,'file too large')
        core.fail(400,'invalid upload')

@routes.get('/api/files/{id}/download')
async def download_file(req):
    u=auth(req); r=core.db().execute('select * from uploads where id=?',(req.match_info['id'],)).fetchone()
    if not r: raise web.HTTPNotFound()
    if r['uploader_id']!=u['id']: core.fail(403,'forbidden')
    import re
    safe=re.sub(r'[^\x20-\x7e]','_',r['filename'])
    return web.FileResponse('/app/data/files/'+r['id'],headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+safe+'"'})

@routes.get('/api/files/{id}')
async def get_file(req):
    u=auth(req); r=core.db().execute('select * from uploads where id=?',(req.match_info['id'],)).fetchone()
    if not r: raise web.HTTPNotFound()
    if r['uploader_id']!=u['id']: core.fail(403,'forbidden')
    fd=dict(r); fd['id']=int(fd['id']); return out({'file':fd})

app=web.Application(middlewares=[mw],client_max_size=12*1024*1024);app.add_routes(routes);app.router.add_get('/',index);app.router.add_static('/static/','/app/static',show_index=False)
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=int(os.getenv('PORT','8000')))

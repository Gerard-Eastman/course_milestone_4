import os,json,re,hashlib,secrets,traceback,sys,datetime,asyncio
from aiohttp import web
import api_static
from core import *
import notify
WAKE=asyncio.Event()
NODE=int(os.getenv('NODE_ID','0'))
routes=web.RouteTableDef()
async def parse(r):
 return await body(r)
@routes.get('/api/ws')
async def ws_handler(r):
 ws=web.WebSocketResponse()
 conn_id=f'{NODE}:{id(ws)}'
 with tx() as c: c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,r['user']['id'],NODE))
 await ws.prepare(r)
 subs={}; q=asyncio.Queue()
 if not hasattr(r.app,'_sockets'): r.app._sockets=[]
 r.app._sockets.append((ws,subs,q))
 async def writer():
  while True:
   item=await q.get()
   if item is None: return
   await ws.send_json(item)
 wt=asyncio.create_task(writer())
 try:
  async for msg in ws:
   if msg.type!=web.WSMsgType.TEXT: continue
   try:x=json.loads(msg.data)
   except: await q.put({'type':'error','error':'invalid JSON'}); continue
   typ=x.get('type'); cid=as_id(x.get('channel_id'))
   if typ not in ('subscribe','resume') or cid is None:
    e={'type':'error','error':'invalid frame'}
    if cid is not None:e['channel_id']=cid
    await q.put(e); continue
   try: ch=get_channel(cid)
   except Err as z:
    await q.put({'type':'error','error':z.msg,'channel_id':cid}); continue
   if ch['is_private'] and not is_ch_member(ch['id'],r['user']['id']):
    await q.put({'type':'error','error':'channel access','channel_id':cid}); continue
   c=db(); head=c.execute('SELECT COALESCE(MAX(event_id),0) h FROM events WHERE channel_id=?',(cid,)).fetchone()['h']
   if typ=='subscribe':
    if cid not in subs: subs[cid]=head
    await q.put({'type':'subscribed','channel_id':cid,'head_event_id':head})
   else:
    k=x.get('since_event_id')
    if not isinstance(k,int) or isinstance(k,bool):
     await q.put({'type':'error','error':'invalid since_event_id','channel_id':cid}); c.close(); continue
    earliest=max(1,head-999)
    if k+1<earliest: await q.put({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
    rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>=? ORDER BY event_id',(cid,max(k+1,earliest))).fetchall(); c.close()
    subs[cid]=head
    for row in rows: await q.put(json.loads(row['payload']))
    await q.put({'type':'resumed','channel_id':cid,'head_event_id':head})
    continue
   c.close()
 finally:
  wt.cancel()
  with tx() as c: c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
  r.app._sockets=[z for z in r.app._sockets if z[0] is not ws]
 return ws

async def ws_tail(app):
 pos=0
 while True:
  try: await asyncio.wait_for(WAKE.wait(),.1)
  except asyncio.TimeoutError: pass
  WAKE.clear()
  c=db(); rows=c.execute('SELECT seq,payload,channel_id,event_id FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall(); c.close()
  if rows:
   pos=rows[-1]['seq']
   for row in rows:
    for ws,subs,q in list(getattr(app,'_sockets',[])):
     if not ws.closed and row['channel_id']==0:
      await q.put(json.loads(row['payload']))
     elif not ws.closed and row['channel_id'] in subs and row['event_id']>subs[row['channel_id']]:
      subs[row['channel_id']]=row['event_id']; await q.put(json.loads(row['payload']))
@routes.get('/api/health')
async def health(r): return web.json_response({'status':'ok','node_id':NODE})
@routes.post('/api/auth/register')
async def register(r):
 x=await parse(r); u=x.get('username'); p=x.get('password')
 if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8: fail(400,'invalid registration')
 salt=secrets.token_hex(16); h=hashlib.sha256((salt+p).encode()).hexdigest(); t=token()
 with tx() as c:
  try:c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(u,x.get('display_name',u) if isinstance(x.get('display_name',u),str) else u,salt,h,now()))
  except Exception: fail(409,'username already exists')
  uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,uid))
 row=user_by_id(uid); return web.json_response({'user':user_obj(row),'token':t},status=201)
@routes.post('/api/auth/login')
async def login(r):
 x=await parse(r); u=x.get('username'); p=x.get('password')
 if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid login')
 row=user_by_id(0)
 c=db(); row=c.execute('SELECT * FROM users WHERE username=?',(u,)).fetchone(); c.close()
 if not row or hashlib.sha256((row['password_salt']+p).encode()).hexdigest()!=row['password_hash']: fail(401,'invalid credentials')
 t=token()
 with tx() as c:c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,row['id']))
 return web.json_response({'user':user_obj(row),'token':t})
@routes.get('/api/auth/me')
async def me(r): return web.json_response({'user':user_obj(r['user'])})
async def mw(app,handler):
 async def wrapped(r):
  try:
   if r.path.startswith('/api/') and r.path!='/api/health' and not (r.path.startswith('/api/auth/register') or r.path.startswith('/api/auth/login')):
    h=r.headers.get('Authorization',''); t=h[7:] if len(h)>=7 and h[:7].lower()=='bearer ' else (r.query.get('token','') if r.path=='/api/ws' else '')
    u=auth_user(t)
    if not u: return web.json_response({'error':'unauthorized'},status=401)
    r['user']=u
   return await handler(r)
  except Err as e:return web.json_response({'error':e.msg},status=e.status)
  except web.HTTPException as e:return web.json_response({'error':e.reason},status=e.status)
  except Exception:
   traceback.print_exc(); return web.json_response({'error':'internal: '+repr(sys.exc_info()[1])},status=500)
 return wrapped
async def index(r):
 try:return web.Response(text=open('/app/static/index.html').read(),content_type='text/html')
 except:return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
async def member_entry(wid,uid):
 c=db(); x=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone(); c.close()
 return member_obj(x)
@routes.post('/api/workspaces')
async def create_workspace(r):
 x=await parse(r); slug=x.get('slug'); name=x.get('name'); jm=x.get('join_mode') or 'open'
 if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
 u=r['user']
 with tx() as c:
  try:
   c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,u['id'],jm,now()))
  except Exception: fail(409,'workspace exists')
  wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; t=now()
  c.execute('INSERT INTO members VALUES(?,?,?,?)',(wid,u['id'],'owner',t))
  c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,u['id'],t))
  cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,u['id'],t))
 ws=get_ws(slug); ch=get_channel(cid)
 return web.json_response({'workspace':ws_obj(ws),'general_channel':channel_obj(ch)},status=201)
@routes.get('/api/workspaces')
async def list_workspaces(r):
 c=db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(r['user']['id'],)).fetchall(); c.close()
 return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def list_members(r):
 w=get_ws(r.match_info['slug']); role=role_of(w['id'],r['user']['id'])
 if not role: fail(403,'not a member')
 c=db(); rows=c.execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall(); c.close()
 return web.json_response({'members':[member_obj(x) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch_workspace(r):
 w=get_ws(r.match_info['slug']); role=role_of(w['id'],r['user']['id'])
 if role not in ('owner','admin'): fail(403,'forbidden')
 x=await parse(r)
 if 'name' in x and (not isinstance(x['name'],str) or not x['name'].strip()): fail(400,'invalid name')
 if 'join_mode' in x and x['join_mode'] not in ('open','invite_only'): fail(400,'invalid join mode')
 with tx() as c:
  if 'name' in x:c.execute('UPDATE workspaces SET name=? WHERE id=?',(x['name'],w['id']))
  if 'join_mode' in x:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(x['join_mode'],w['id']))
 return web.json_response({'workspace':ws_obj(get_ws(w['slug']))})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(r):
 w=get_ws(r.match_info['slug']); caller=role_of(w['id'],r['user']['id'])
 if caller not in ('owner','admin'): fail(403,'forbidden')
 x=await parse(r); nr=x.get('role')
 if nr not in ('admin','member','guest'): fail(400,'invalid role')
 uid=as_id(r.match_info['user_id'])
 target=role_of(w['id'],uid) if uid is not None else None
 if not target: fail(404,'member not found')
 if uid==w['owner_id']: fail(403,'cannot change owner')
 if caller=='admin' and target=='admin' and uid!=r['user']['id']: fail(403,'forbidden')
 with tx() as c:c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],uid))
 return web.json_response({'member':await member_entry(w['id'],uid)})
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(r):
 w=get_ws(r.match_info['slug']); role=role_of(w['id'],r['user']['id'])
 if role not in ('owner','admin','member'): fail(403,'forbidden')
 x=await parse(r); name=x.get('name'); private=x.get('is_private',False); topic=x.get('topic','')
 if topic is None: topic=''
 if private is None: private=False
 if role=='guest' or (role=='member' and private is True): fail(403,'forbidden')
 if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
 with tx() as c:
  try:c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,r['user']['id'],now()))
  except Exception: fail(409,'channel exists')
  cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,r['user']['id'],now()))
 return web.json_response({'channel':channel_obj(get_channel(cid))},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join_channel(r):
 ch=get_channel(int(r.match_info['id']))
 if ch['is_archived']: fail(423,'channel archived')
 uid=r['user']['id']
 if ch['is_dm']:
  if is_ch_member(ch['id'],uid): return web.json_response({'channel':channel_obj(ch)})
  fail(403,'private channel')
 c=db(); wr=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c.close()
 w=get_ws((lambda z:z['slug'])(wr))
 if ch['is_private']:
  if is_ch_member(ch['id'],uid): return web.json_response({'channel':channel_obj(ch)})
  fail(403,'private channel')
 role=role_of(w['id'],uid)
 if not role and w['join_mode']=='invite_only': fail(403,'not a member')
 if role=='guest': fail(403,'forbidden')
 with tx() as c:
  if not role: c.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
  before=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
  if not before:
   c.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],uid,now()))
   emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(user_by_id(uid))})
 return web.json_response({'channel':channel_obj(get_channel(ch['id']))})
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer_ownership(r):
 w=get_ws(r.match_info['slug'])
 if role_of(w['id'],r['user']['id'])!='owner': fail(403,'forbidden')
 x=await parse(r); uid=as_id(x.get('new_owner_id'))
 if uid is None or role_of(w['id'],uid)!='admin': fail(400,'target must be admin')
 with tx() as c:
  c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],w['owner_id']))
  c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],uid))
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(uid,w['id']))
 nw=get_ws(w['slug'])
 return web.json_response({'workspace':ws_obj(nw),'member':await member_entry(w['id'],uid)})

@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(r):
 w=get_ws(r.match_info['slug']); role=role_of(w['id'],r['user']['id'])
 if role not in ('owner','admin'): fail(403,'forbidden')
 x=await parse(r); mi=x.get('max_uses'); ei=x.get('expires_in_seconds')
 if mi is not None and (not isinstance(mi,int) or isinstance(mi,bool) or mi<1): fail(400,'invalid max_uses')
 if ei is not None and (not isinstance(ei,int) or isinstance(ei,bool)): fail(400,'invalid expiry')
 iid=x.get('invited_user_id'); uname=x.get('invited_username')
 if iid is not None and as_id(iid) is None: fail(400,'invalid invited_user_id')
 if uname is not None and not isinstance(uname,str): fail(400,'invalid invited_username')
 target_id=as_id(iid) if iid is not None else None
 target_by_name=None
 if uname is not None:
  c=db(); target_by_name=c.execute('SELECT * FROM users WHERE username=?',(uname,)).fetchone(); c.close()
  if not target_by_name: fail(404,'user not found')
  if target_id is not None and target_id!=target_by_name['id']: fail(400,'targets differ')
  target_id=target_by_name['id']
 if target_id is not None and not user_by_id(target_id): fail(404,'user not found')
 created=now(); exp=None
 if ei is not None:
  exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=ei)).isoformat(timespec='milliseconds').replace('+00:00','Z')
 code=secrets.token_hex(8)
 with tx() as c:
  c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?,?,?,?)',(code,w['id'],r['user']['id'],target_id,1 if target_id is not None else (mi if mi is not None else 1),0,exp,0,created))
  row=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
 return web.json_response({'invitation':invitation_obj(row)},status=201)

@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(r):
 w=get_ws(r.match_info['slug']); role=role_of(w['id'],r['user']['id'])
 if role not in ('owner','admin'): fail(403,'forbidden')
 c=db(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses ORDER BY created_at',(w['id'],)).fetchall(); c.close()
 out=[]
 for x in rows:
  if x['expires_at'] is not None and datetime.datetime.now(datetime.timezone.utc) >= datetime.datetime.fromisoformat(x['expires_at'].replace('Z','+00:00')): continue
  out.append(invitation_obj(x))
 return web.json_response({'invitations':out})

@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(r):
 w=get_ws(r.match_info['slug']); role=role_of(w['id'],r['user']['id'])
 if role not in ('owner','admin'): fail(403,'forbidden')
 c=db(); row=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(r.match_info['code'],w['id'])).fetchone(); c.close()
 if not row: fail(404,'invitation not found')
 with tx() as c:c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(row['code'],))
 return web.json_response({'deleted':True})

@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(r):
 code=r.match_info['code']; uid=r['user']['id']
 c=db(); row=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone(); c.close()
 if not row or row['revoked'] or row['uses']>=row['max_uses'] or (row['expires_at'] is not None and datetime.datetime.now(datetime.timezone.utc) >= datetime.datetime.fromisoformat(row['expires_at'].replace('Z','+00:00'))): fail(404,'invitation not found')
 if row['invited_user_id'] is not None and row['invited_user_id']!=uid: fail(403,'invitation targeted')
 wrow=db(); w=wrow.execute('SELECT * FROM workspaces WHERE id=?',(row['workspace_id'],)).fetchone(); wrow.close()
 existing=role_of(row['workspace_id'],uid)
 if existing:
  return web.json_response({'workspace':ws_obj(w),'member':await member_entry(row['workspace_id'],uid)})
 with tx() as c:
  cur=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND revoked=0 AND uses<max_uses',(code,))
  if cur.rowcount!=1: fail(404,'invitation not found')
  c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(row['workspace_id'],uid,'member',now()))
 return web.json_response({'workspace':ws_obj(w),'member':await member_entry(row['workspace_id'],uid)})

@routes.get('/api/workspaces/{slug}')
async def workspace_detail(r):
 w=get_ws(r.match_info['slug']); uid=r['user']['id']; role=role_of(w['id'],uid)
 if not role and w['join_mode']=='invite_only': fail(403,'not a member')
 c=db(); rows=c.execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall(); c.close()
 incp=r.query.get('include_private','').lower() in ('1','true')
 inca=r.query.get('include_archived','').lower() in ('1','true')
 out=[]
 for ch in rows:
  if ch['is_dm']: continue
  if ch['is_archived'] and not inca: continue
  if ch['is_private'] and not is_ch_member(ch['id'],uid) and not (incp and role in ('owner','admin')): continue
  out.append(channel_obj(ch))
 return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[read_state(uid,z['id']) for z in rows if z['id'] in [q['id'] for q in out]]})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(r):
 ch=get_channel(int(r.match_info['id'])); not_archived(ch); uid=r['user']['id']
 if not (is_ch_member(ch['id'],uid) or (role_of(ch['workspace_id'],uid)=='owner')): fail(403,'forbidden')
 x=await parse(r)
 if 'topic' in x and x['topic'] is not None:
  if not isinstance(x['topic'],str) or len(x['topic'])>250: fail(400,'invalid topic')
  with tx() as c:
   c.execute('UPDATE channels SET topic=? WHERE id=?',(x['topic'],ch['id']))
   z=dict(ch); z['topic']=x['topic']; emit(c,ch['id'],'channel.updated',{'channel':channel_obj(z)})
 elif 'topic' in x and x['topic'] is None: fail(400,'invalid topic')
 return web.json_response({'channel':channel_obj(get_channel(ch['id']))})

@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave_channel(r):
 ch=get_channel(int(r.match_info['id']))
 with tx() as c:
  cur=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],r['user']['id']))
  if cur.rowcount: emit(c,ch['id'],'member.left',{'user_id':r['user']['id'],'user':user_obj(r['user'])})
 return web.json_response({'channel':channel_obj(get_channel(ch['id']))})

@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(r):
 ch=get_channel(int(r.match_info['id'])); need_access(r['user']['id'],ch)
 c=db(); rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall(); c.close()
 return web.json_response({'members':[user_obj(x) for x in rows]})

async def set_archive(r,flag):
 ch=get_channel(int(r.match_info['id']))
 if role_of(ch['workspace_id'],r['user']['id'])!='owner': fail(403,'forbidden')
 with tx() as c:
  changed=bool(ch['is_archived'])!=bool(flag)
  c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),ch['id']))
  if changed:
   z=dict(ch); z['is_archived']=int(flag); emit(c,ch['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':channel_obj(z)})
 return web.json_response({'channel':channel_obj(get_channel(ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive_channel(r): return await set_archive(r,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive_channel(r): return await set_archive(r,False)

def qlimit(r):
 v=r.query.get('limit','50')
 if v=='':v='50'
 if not v.isdigit() or not 1<=int(v)<=200: fail(400,'invalid limit')
 return int(v)
def getmsg(i):
 c=db(); x=c.execute('SELECT * FROM messages WHERE id=?',(i,)).fetchone(); c.close()
 if not x or x['deleted']: fail(404,'message not found')
 return x
def command_of(raw):
 if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
 z=raw[1:]; m=re.match(r'([^\s]*)(?:\s+(.*))?$',z,re.S)
 if not m:return (None,None)
 return m.group(1), (m.group(2) or '').strip()
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(r):
 ch=get_channel(int(r.match_info['id'])); x=await parse(r); b=x.get('body')
 cmd,text=command_of(b) if isinstance(b,str) else (None,None)
 if cmd is not None and cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
 if ch['is_archived']:
  if cmd!='unarchive': fail(423,'channel archived')
  if role_of(ch['workspace_id'],r['user']['id'])!='owner': fail(403,'forbidden')
 elif cmd!='unarchive': need_access(r['user']['id'],ch)
 if not isinstance(b,str) or not b.strip(): fail(400,'invalid body')
 if cmd in ('topic','archive','unarchive','invite'):
  uid=r['user']['id']
  if cmd=='topic':
   if not (is_ch_member(ch['id'],uid) or role_of(ch['workspace_id'],uid)=='owner'): fail(403,'forbidden')
   if len(text)>250: fail(400,'invalid topic')
   with tx() as c:
    c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
    z=dict(ch); z['topic']=text; emit(c,ch['id'],'channel.updated',{'channel':channel_obj(z)})
   return web.json_response({'message':None,'channel':channel_obj(get_channel(ch['id']))},status=201)
  if cmd in ('archive','unarchive'):
   if role_of(ch['workspace_id'],uid)!='owner': fail(403,'forbidden')
   flag=cmd=='archive'
   with tx() as c:
    changed=bool(ch['is_archived'])!=flag; c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),ch['id']))
    if changed:
     z=dict(ch); z['is_archived']=int(flag); emit(c,ch['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':channel_obj(z)})
   return web.json_response({'message':None,'channel':channel_obj(get_channel(ch['id']))},status=201)
  if not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
  uname=text[1:]; c=db(); target=c.execute('SELECT * FROM users WHERE username=?',(uname,)).fetchone(); c.close()
  if not target or not role_of(ch['workspace_id'],target['id']): fail(400,'invalid invite')
  with tx() as c:
   exists=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],target['id'])).fetchone()
   if not exists:
    c.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],target['id'],now()))
    emit(c,ch['id'],'member.joined',{'user_id':target['id'],'user':user_obj(target)})
  return web.json_response({'message':None,'channel':channel_obj(get_channel(ch['id'])),'invited_user':user_obj(target)},status=201)
 if cmd=='me' and not text: fail(400,'missing command text')
 if cmd=='shrug': b=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
 fids=x.get('file_ids')
 if fids is None: fids=[]
 if not isinstance(fids,list) or len(set(map(str,fids)))!=len(fids): fail(400,'invalid file')
 fids2=[]
 for fi in fids:
  ii=as_id(fi)
  if ii is None: fail(400,'invalid file')
  fids2.append(ii)
 if fids2:
  c0=db(); qs=','.join('?'*len(fids2)); fs=c0.execute(f'SELECT * FROM files WHERE id IN ({qs})',tuple(fids2)).fetchall(); c0.close()
  if len(fs)!=len(fids2) or any(z['uploader_id']!=r['user']['id'] or z['message_id'] is not None for z in fs): fail(400,'invalid file')
 pid=x.get('parent_id')
 if pid is not None:
  pid=as_id(pid)
  if pid is None: fail(400,'invalid parent')
  p=getmsg(pid)
  if p['channel_id']!=ch['id']: fail(400,'parent channel')
 with tx() as c:
  t=now();c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],r['user']['id'],b,pid,t)); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
  for mi in resolve_mentions(b,ch['id'],r['user']['id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,mi))
  for pp,fi in enumerate(fids2): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pp,fi))
  row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); mo=message_obj(row); fs=c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall(); mo['files']=[file_obj(z) for z in fs]; eid=emit(c,ch['id'],'message.reply' if pid else 'message.created',{'message':mo,**({'parent_id':pid} if pid else {})});c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
 return web.json_response({'message':message_obj(getmsg(mid))},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(r):
 ch=get_channel(int(r.match_info['id']));need_access(r['user']['id'],ch); lim=qlimit(r); cur=r.query.get('cursor'); last=dec_cursor(cur,'messages') if cur else None
 c=db(); sql='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'+(' AND id<?' if last else '')+' ORDER BY id DESC LIMIT ?'; rows=c.execute(sql,(ch['id'],last,lim+1) if last else (ch['id'],lim+1)).fetchall();c.close(); more=len(rows)>lim;rows=rows[:lim]
 return web.json_response({'messages':[message_obj(x) for x in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def list_replies(r):
 p=getmsg(int(r.match_info['id']));ch=get_channel(p['channel_id']);need_access(r['user']['id'],ch);lim=qlimit(r);cur=r.query.get('cursor');last=dec_cursor(cur,'replies') if cur else None
 c=db();sql='SELECT * FROM messages WHERE channel_id=? AND parent_id=? AND deleted=0'+(' AND id>?' if last else '')+' ORDER BY id ASC LIMIT ?';rows=c.execute(sql,(ch['id'],p['id'],last,lim+1) if last else (ch['id'],p['id'],lim+1)).fetchall();c.close();more=len(rows)>lim;rows=rows[:lim]
 return web.json_response({'replies':[message_obj(x) for x in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit_message(r):
 c=db();m=c.execute('SELECT * FROM messages WHERE id=?',(int(r.match_info['id']),)).fetchone();c.close()
 if not m: fail(404,'message not found')
 ch=get_channel(m['channel_id']);not_archived(ch)
 if m['deleted']: fail(409,'message deleted')
 if m['author_id']!=r['user']['id']:fail(403,'forbidden')
 x=await parse(r);b=x.get('body')
 if not isinstance(b,str) or not b.strip():fail(400,'invalid body')
 with tx() as c:
  t=now(); c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b,t,m['id'])); c.execute('DELETE FROM mentions WHERE message_id=?',(m['id'],))
  for mi in resolve_mentions(b,ch['id'],r['user']['id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(m['id'],mi))
  row=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); emit(c,ch['id'],'message.updated',{'message':message_obj(row)})
 return web.json_response({'message':message_obj(getmsg(m['id']))})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete_message(r):
 c=db();m=c.execute('SELECT * FROM messages WHERE id=?',(int(r.match_info['id']),)).fetchone();c.close()
 if not m: fail(404,'message not found')
 ch=get_channel(m['channel_id']);not_archived(ch)
 if m['author_id']!=r['user']['id'] and role_of(ch['workspace_id'],r['user']['id'])!='owner':fail(403,'forbidden')
 if not m['deleted']:
  with tx() as c:c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],));emit(c,ch['id'],'message.deleted',{'message_id':m['id'],'parent_id':m['parent_id'],'message':{'id':m['id'],'channel_id':ch['id'],'parent_id':m['parent_id']}})
 return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(r):
 m=getmsg(int(r.match_info['id']));ch=get_channel(m['channel_id']);not_archived(ch);need_access(r['user']['id'],ch);x=await parse(r);e=x.get('emoji')
 if not isinstance(e,str) or not e:fail(400,'invalid emoji')
 with tx() as c:
  old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],r['user']['id'],e)).fetchone()
  if not old:
   c.execute('INSERT INTO reactions VALUES(?,?,?)',(m['id'],r['user']['id'],e))
   rs=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(m['id'],)).fetchall(); groups=[]
   for zz in rs:
    gg=next((aa for aa in groups if aa['emoji']==zz['emoji']),None)
    if not gg: gg={'emoji':zz['emoji'],'count':0,'user_ids':[]}; groups.append(gg)
    gg['count']+=1; gg['user_ids'].append(zz['user_id'])
   emit(c,ch['id'],'reaction.added',{'message_id':m['id'],'emoji':e,'user_id':r['user']['id'],'reactions':groups})
 return web.json_response({'reactions':message_obj(getmsg(m['id']))['reactions']})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(r):
 m=getmsg(int(r.match_info['id']));ch=get_channel(m['channel_id']);not_archived(ch);need_access(r['user']['id'],ch)
 with tx() as c:
  old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],r['user']['id'],r.match_info['emoji'])).fetchone()
  if old:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],r['user']['id'],r.match_info['emoji']))
   rs=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(m['id'],)).fetchall(); groups=[]
   for zz in rs:
    gg=next((aa for aa in groups if aa['emoji']==zz['emoji']),None)
    if not gg: gg={'emoji':zz['emoji'],'count':0,'user_ids':[]}; groups.append(gg)
    gg['count']+=1; gg['user_ids'].append(zz['user_id'])
   emit(c,ch['id'],'reaction.removed',{'message_id':m['id'],'emoji':r.match_info['emoji'],'user_id':r['user']['id'],'reactions':groups})
 return web.json_response({'reactions':message_obj(getmsg(m['id']))['reactions']})

@routes.get('/api/search')
async def search(r):
 q=r.query.get('q','').strip()
 if not q: fail(400,'query required')
 lim=qlimit(r); cur=r.query.get('cursor'); last=dec_cursor(cur,'search') if cur else None; wid=r.query.get('workspace_id')
 if wid is not None and as_id(wid) is None: fail(400,'invalid workspace')
 pat='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'; c=db(); rows=c.execute('SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id JOIN members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=? WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE "\\" AND (? IS NULL OR ch.workspace_id=?)'+(' AND m.id<?' if last else '')+' ORDER BY m.id DESC LIMIT ?', (r['user']['id'],pat,wid,as_id(wid),last,lim+1) if last else (r['user']['id'],pat,wid,as_id(wid),lim+1)).fetchall(); c.close(); rows=[z for z in rows if can_access(r['user']['id'],get_channel(z['channel_id']))]; more=len(rows)>lim; rows=rows[:lim]
 return web.json_response({'results':[message_obj(z) for z in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin_message(r):
 m=getmsg(int(r.match_info['id'])); ch=get_channel(m['channel_id']); not_archived(ch); need_access(r['user']['id'],ch); c=db(); z=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone(); c.close()
 if z:return web.json_response({'pin':{'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}})
 t=now()
 with tx() as c:c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(m['id'],ch['id'],r['user']['id'],t))
 return web.json_response({'pin':{'message_id':m['id'],'pinned_by':r['user']['id'],'pinned_at':t}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin_message(r):
 m=getmsg(int(r.match_info['id'])); ch=get_channel(m['channel_id']); not_archived(ch); need_access(r['user']['id'],ch)
 with tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
 return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(r):
 ch=get_channel(int(r.match_info['id'])); need_access(r['user']['id'],ch); lim=qlimit(r); cur=r.query.get('cursor'); last=dec_cursor(cur,'pins') if cur else None; c=db(); sql='SELECT p.id AS pin_id,p.message_id,p.pinned_by,p.pinned_at,m.id,m.channel_id,m.author_id,m.body,m.parent_id,m.event_id,m.created_at,m.edited_at,m.deleted FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'+(' AND p.id<?' if last else '')+' ORDER BY p.id DESC LIMIT ?'; rows=c.execute(sql,(ch['id'],last,lim+1) if last else (ch['id'],lim+1)).fetchall(); c.close(); more=len(rows)>lim; rows=rows[:lim]
 return web.json_response({'pins':[{'message':message_obj(z),'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']} for z in rows],'next_cursor':enc_cursor('pins',rows[-1]['pin_id']) if more else None})
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(r):
 ch=get_channel(int(r.match_info['id'])); need_access(r['user']['id'],ch); return web.json_response({'read_state':read_state(r['user']['id'],ch['id'])})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(r):
 ch=get_channel(int(r.match_info['id'])); need_access(r['user']['id'],ch); x=await parse(r); n=x.get('last_read_event_id')
 if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,'invalid read state')
 old=read_state(r['user']['id'],ch['id'])['last_read_event_id']
 if n>old:
  with tx() as c:c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(r['user']['id'],ch['id'],n))
 return web.json_response({'read_state':read_state(r['user']['id'],ch['id'])})

async def startup_tail(a):
 a['_tail']=asyncio.create_task(ws_tail(a))
 notify.start(WAKE.set)
 ON_COMMIT.extend((WAKE.set,notify.publish))
@routes.post('/api/dms')
async def create_dm(r):
 x=await parse(r); uid=as_id(x.get('user_id'))
 if uid is None or uid==r['user']['id']: fail(400,'invalid user_id')
 if not user_by_id(uid): fail(404,'user not found')
 lo,hi=sorted((r['user']['id'],uid)); name=f'dm:{lo}:{hi}'
 with tx() as c:
  old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
  if old: cid=old['id']
  else:
   z=c.execute('SELECT MIN(w.id) AS wid FROM workspaces w JOIN members a ON a.workspace_id=w.id AND a.user_id=? JOIN members b ON b.workspace_id=w.id AND b.user_id=?',(r['user']['id'],uid)).fetchone()
   wid=z['wid'] if z['wid'] is not None else 0; t=now()
   c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,r['user']['id'],t))
   cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
   c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,r['user']['id'],t))
   c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,uid,t))
 return web.json_response({'channel_id':cid})

def file_obj(x):
 return {'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']}
def files_of(mid):
 c=db(); rows=c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall(); c.close(); return [file_obj(x) for x in rows]
@routes.post('/api/files')
async def upload_file(r):
 if not r.content_type.startswith('multipart/form-data'): fail(400,'multipart required')
 try: form=await r.post()
 except Exception: fail(400,'invalid multipart')
 f=form.get('file')
 if not isinstance(f,web.FileField): fail(400,'file required')
 data=f.file.read()
 if len(data)>10485760: fail(413,'file too large')
 ct=f.content_type or 'application/octet-stream'; name=f.filename or ''
 if not name: fail(400,'file required')
 t=now()
 with tx() as c:
  c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(r['user']['id'],name,ct,len(data),t))
  fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
  os.makedirs('/app/data/files',exist_ok=True)
  with open(f'/app/data/files/{fid}','wb') as out: out.write(data)
 row=db(); z=row.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); row.close()
 return web.json_response({'file':file_obj(z)},status=201)
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(r):
 c=db(); z=c.execute('SELECT * FROM files WHERE id=?',(int(r.match_info['id']),)).fetchone(); c.close()
 if not z: fail(404,'file not found')
 return web.json_response({'file':file_obj(z)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(r):
 c=db(); z=c.execute('SELECT * FROM files WHERE id=?',(int(r.match_info['id']),)).fetchone(); c.close()
 if not z: fail(404,'file not found')
 safe=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in z['filename'])
 return web.Response(body=open(f"/app/data/files/{z['id']}",'rb').read(),headers={'Content-Type':z['content_type'],'Content-Disposition':f'attachment; filename="{safe}"'})

def group_obj(x):
 c=db(); ids=[z['user_id'] for z in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(x['id'],)).fetchall()]; c.close()
 return {'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':ids}
def group_rows(wid):
 c=db(); z=c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(wid,)).fetchall(); c.close(); return z
def validate_group(x,wid):
 h=x.get('handle')
 if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): fail(400,'invalid handle')
 n=x.get('name',h)
 if n is None:n=h
 if not isinstance(n,str) or not n.strip() or len(n)>80: fail(400,'invalid name')
 ids=x.get('user_ids',[])
 if ids is None:ids=[]
 if not isinstance(ids,list):fail(400,'invalid user_ids')
 out=[]
 for v in ids:
  i=as_id(v)
  if i is None:fail(400,'invalid user_ids')
  if i not in out: out.append(i)
 if out:
  c=db(); q=','.join('?'*len(out)); rows=c.execute(f'SELECT user_id FROM members WHERE workspace_id=? AND user_id IN ({q})',(wid,*out)).fetchall(); c.close()
  if len(rows)!=len(out):fail(400,'invalid user_ids')
 return h,n,out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(r):
 w=get_ws(r.match_info['slug'])
 if not role_of(w['id'],r['user']['id']):fail(403,'not a member')
 return web.json_response({'groups':[group_obj(x) for x in group_rows(w['id'])]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(r):
 w=get_ws(r.match_info['slug'])
 if not role_of(w['id'],r['user']['id']):fail(403,'not a member')
 x=await parse(r); h,n,ids=validate_group(x,w['id'])
 with tx() as c:
  try:c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,n,r['user']['id'],now()))
  except Exception:fail(409,'group exists')
  gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
  for i in ids:c.execute('INSERT INTO group_members VALUES(?,?)',(gid,i))
 row=db(); g=row.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone();row.close()
 return web.json_response({'group':group_obj(g)},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(r):
 w=get_ws(r.match_info['slug']); c=db(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],r.match_info['handle'])).fetchone();c.close()
 if not g:fail(404,'group not found')
 if r['user']['id']!=g['created_by'] and role_of(w['id'],r['user']['id'])!='owner':fail(403,'forbidden')
 x=await parse(r); y=dict(x); y['handle']=g['handle']
 if 'name' not in y:y['name']=g['name']
 if 'user_ids' not in y:
  cc=db(); y['user_ids']=[z['user_id'] for z in cc.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],)).fetchall()];cc.close()
 h,n,ids=validate_group(y,w['id'])
 with tx() as c:
  c.execute('UPDATE groups SET name=? WHERE id=?',(n,g['id']));c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
  for i in ids:c.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],i))
 row=db(); z=row.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone();row.close()
 return web.json_response({'group':group_obj(z)})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(r):
 w=get_ws(r.match_info['slug']); c=db();g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],r.match_info['handle'])).fetchone();c.close()
 if not g:return web.json_response({'deleted':True})
 if r['user']['id']!=g['created_by'] and role_of(w['id'],r['user']['id'])!='owner':fail(403,'forbidden')
 with tx() as c:c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],));c.execute('DELETE FROM groups WHERE id=?',(g['id'],))
 return web.json_response({'deleted':True})

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(r):
 u=user_by_id(int(r.match_info['id']))
 if not u: fail(404,'user not found')
 return web.json_response({'user':user_obj(u)})
@routes.patch('/api/users/me')
async def patch_me(r):
 x=await parse(r); allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
 for k in allowed:
  if k in x and not isinstance(x[k],str): fail(400,'invalid profile')
 if 'display_name' in x and (not x['display_name'].strip() or len(x['display_name'])>80): fail(400,'invalid display_name')
 if 'status_text' in x and len(x['status_text'])>100: fail(400,'invalid status_text')
 if 'status_emoji' in x and len(x['status_emoji'])>64: fail(400,'invalid status_emoji')
 if 'avatar_url' in x and len(x['avatar_url'])>500: fail(400,'invalid avatar_url')
 if 'timezone' in x:
  if len(x['timezone'])<1 or len(x['timezone'])>64: fail(400,'invalid timezone')
  try:
   from zoneinfo import ZoneInfo
   ZoneInfo(x['timezone'])
  except Exception: fail(400,'invalid timezone')
 uid=r['user']['id']
 with tx() as c:
  sets=[k+'=?' for k in allowed if k in x]
  vals=[x[k] for k in allowed if k in x]
  if sets:
   c.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',(*vals,uid))
  row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
  emit_global(c,{'type':'user.updated','user':user_obj(row)})
 return web.json_response({'user':user_obj(user_by_id(uid))})

app=web.Application(middlewares=[mw],client_max_size=67108864); app.add_routes(api_static.routes); app.add_routes(routes); app.router.add_get('/',index); app.on_startup.append(startup_tail)

if __name__=='__main__':
 web.run_app(app,host='127.0.0.1',port=int(os.getenv('PORT','8000')))

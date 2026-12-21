import os,json,re,sqlite3,asyncio
from aiohttp import web,WSMsgType
from core import *
N=int(os.getenv('NODE_ID','0')); PORT=int(os.getenv('PORT','8000'))
routes=web.RouteTableDef()
def j(x,status=200): return web.json_response(x,status=status)
def enc_cursor(n,kind='m'):
 return __import__('base64').urlsafe_b64encode((kind+':'+str(int(n))).encode()).decode().rstrip('=')
def dec_cursor(v,kind='m'):
 try:
  if not isinstance(v,str) or not v:raise ValueError()
  raw=__import__('base64').urlsafe_b64decode(v+'='*((4-len(v)%4)%4)).decode()
  if not raw.startswith(kind+':'):raise ValueError()
  n=int(raw.split(':',1)[1])
  if enc_cursor(n,kind)!=v:raise ValueError()
  return n
 except Exception:raise ValueError()

@web.middleware
async def mw(req,handler):
 if req.path in ('/','/api/health') or req.path.startswith('/static/'): return await handler(req)
 if req.path.startswith('/api/auth/register') or req.path.startswith('/api/auth/login'): return await handler(req)
 if req.path=='/api/ws':
  t=req.query.get('token','')
 else:
  a=req.headers.get('Authorization',''); t=a.split(' ',1)[1] if len(a.split(' ',1))==2 and a.split(' ',1)[0].lower()=='bearer' else ''
 c=db(); u=c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(t,)).fetchone()
 if not u:return j({'error':'unauthorized'},401)
 req['u']=u; req['c']=c
 try:return await handler(req)
 except web.HTTPException as e:return j({'error':e.reason},e.status)
 except sqlite3.IntegrityError:return j({'error':'conflict'},409)
 except Exception as e:
  print(repr(e)); return j({'error':'internal'},500)
def body(req):
 try:return json.loads(req._read_bytes.decode()) if req._read_bytes else {}
 except:return {}
async def parse(req):
 try:return await req.json() if req.content_length else {}
 except:return None
@routes.get('/api/health')
async def health(req):return j({'status':'ok','node_id':N})
async def ws_handler(req):
 c0=db(); conn_id=f'{N}:{secrets.token_hex(8)}'; c0.execute('insert or replace into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,req['u']['id'],N))
 wsock=web.WebSocketResponse()
 try: await wsock.prepare(req)
 except Exception:
  c0.execute('delete from presence where conn_id=?',(conn_id,)); raise
 
 subs={}
 global_last=0
 async def sender():
  nonlocal global_last
  while not wsock.closed:
   await asyncio.sleep(.05)
   c=db()
   for pe in c.execute('select * from profile_events where id>? order by id',(global_last,)).fetchall():
    try:
     z=json.loads(pe['payload']);await wsock.send_json(z);global_last=pe['id']
    except Exception:return
   for cid,last in list(subs.items()):
    rows=c.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall()
    for e in rows:
     try:
      z=json.loads(e['payload']); z['type']=e['kind']; z['event_id']=e['event_id']; z['channel_id']=cid
      await wsock.send_json(z); subs[cid]=e['event_id']
     except Exception:return
 sendtask=asyncio.create_task(sender())
 try:
  async for m in wsock:
   if m.type==WSMsgType.TEXT:
    try:
     x=json.loads(m.data); cid=int(x.get('channel_id'))
     c=db(); ar,am=access(c,req['u']['id'],cid)
     if not ar:
      await wsock.send_json({'type':'error','error':'forbidden','channel_id':cid})
      continue
     head=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0]
     if x.get('type')=='subscribe':
      subs[cid]=head; await wsock.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
     elif x.get('type')=='resume':
      since=int(x.get('since_event_id',0))
      for e in c.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall():
       z=json.loads(e['payload']);z['type']=e['kind'];z['event_id']=e['event_id'];z['channel_id']=cid
       await wsock.send_json(z)
      subs[cid]=head
      await wsock.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
    except Exception: pass
 finally:
  sendtask.cancel()
  db().execute('delete from presence where conn_id=?',(conn_id,))
 return wsock
def emit_event(c,cid,kind,payload):
 n=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0]
 c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,n,kind,json.dumps(payload)))
 return n

@routes.post('/api/auth/register')
async def register(req):
 b=await parse(req)
 if not isinstance(b,dict) or not isinstance(b.get('username'),str) or not isinstance(b.get('password'),str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',b.get('username','')) or len(b.get('password',''))<8:return j({'error':'invalid registration'},400)
 c=db(); s,h=pwd(b['password'])
 try:
  cur=c.execute('insert into users(username,display_name,password_salt,password_hash,created_at) values(?,?,?,?,?)',(b['username'],b.get('display_name') or b['username'],s,h,now()))
  uid=cur.lastrowid;t=token(c,uid);u=c.execute('select * from users where id=?',(uid,)).fetchone()
  return j({'user':user(u),'token':t},201)
 except sqlite3.IntegrityError:return j({'error':'duplicate username'},409)
@routes.post('/api/auth/login')
async def login(req):
 b=await parse(req)
 if not isinstance(b,dict) or not isinstance(b.get('username'),str) or not isinstance(b.get('password'),str) or not b.get('username'):return j({'error':'invalid login'},400)
 c=db();u=c.execute('select * from users where username=?',(b['username'],)).fetchone()
 if not u or not okpwd(b['password'],u['password_salt'],u['password_hash']):return j({'error':'invalid credentials'},401)
 return j({'user':user(u),'token':token(c,u['id'])})
@routes.get('/api/auth/me')
async def me(req):return j({'user':user(req['u'])})
@routes.get('/api/users/{id:\d+}')
async def getuser(req):
 r=req['c'].execute('select * from users where id=?',(req.match_info['id'],)).fetchone()
 return j({'user':user(r)}) if r else j({'error':'not found'},404)
@routes.get('/api/workspaces')
async def workspaces(req):
 c=req['c']; rows=c.execute('select distinct w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(req['u']['id'],)).fetchall()
 return j({'workspaces':[ws(x) for x in rows]})
@routes.post('/api/workspaces')
async def createws(req):
 b=await parse(req);c=req['c']
 if not isinstance(b,dict) or not isinstance(b.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b['slug']) or not isinstance(b.get('name'),str) or not b['name'].strip() or (b.get('join_mode') not in (None,'open','invite_only')): return j({'error':'invalid workspace'},400)
 try:
  t=now(); mode=b.get('join_mode') or 'open';x=c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(b['slug'],b['name'],req['u']['id'],mode,t));wid=x.lastrowid
  c.execute('insert into members values(?,?,?,?)',(wid,req['u']['id'],'owner',t));x=c.execute('insert into channels(workspace_id,name,created_by,created_at) values(?,?,?,?)',(wid,'general',req['u']['id'],t));cid=x.lastrowid;c.execute('insert into channel_members values(?,?,?)',(cid,req['u']['id'],t))
  return j({'workspace':ws(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
 except sqlite3.IntegrityError:return j({'error':'duplicate slug'},409)
def member_obj(c,r):
 u=c.execute('select * from users where id=?',(r['user_id'],)).fetchone()
 return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user(u)}
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
 c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 if not member(c,req['u']['id'],w['id']):return j({'error':'forbidden'},403)
 return j({'members':[member_obj(c,x) for x in c.execute('select * from members where workspace_id=? order by user_id',(w['id'],)).fetchall()]})
@routes.patch('/api/workspaces/{slug}')
async def patchws(req):
 b=await parse(req);c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 m=member(c,req['u']['id'],w['id'])
 if not m or m['role'] not in ('owner','admin'):return j({'error':'forbidden'},403)
 if not isinstance(b,dict):return j({'error':'invalid body'},400)
 if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()):return j({'error':'invalid name'},400)
 if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return j({'error':'invalid join_mode'},400)
 vals=[];args=[]
 for k in ('name','join_mode'):
  if k in b: vals.append(k+'=?');args.append(b[k])
 if vals:c.execute('update workspaces set '+','.join(vals)+' where id=?',args+[w['id']])
 return j({'workspace':ws(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patchmember(req):
 b=await parse(req);c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 caller=member(c,req['u']['id'],w['id'])
 if not caller or caller['role'] not in ('owner','admin'):return j({'error':'forbidden'},403)
 if not isinstance(b,dict) or b.get('role') not in ('admin','member','guest'):return j({'error':'invalid role'},400)
 rawid=req.match_info['user_id']
 if not rawid.isdigit():return j({'error':'not found'},404)
 tid=int(rawid);target=member(c,tid,w['id'])
 if not target:return j({'error':'not found'},404)
 if target['role']=='owner' or (caller['role']=='admin' and target['role']=='admin' and tid!=req['u']['id']):return j({'error':'forbidden'},403)
 c.execute('update members set role=? where workspace_id=? and user_id=?',(b['role'],w['id'],tid))
 return j({'member':member_obj(c,c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone())})
@routes.get('/api/workspaces/{slug}')
async def detail(req):
 c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 wm=member(c,req['u']['id'],w['id'])
 if not wm and w['join_mode']=='invite_only':return j({'error':'forbidden'},403)
 incp=req.query.get('include_private','').lower() in ('1','true'); inca=req.query.get('include_archived','').lower() in ('1','true')
 rows=[]
 for z in c.execute('select * from channels where workspace_id=? and is_dm=0 order by id',(w['id'],)).fetchall():
  cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(z['id'],req['u']['id'])).fetchone()
  if z['is_archived'] and not inca:continue
  if z['is_private'] and not cm and not (wm and wm['role'] in ('owner','admin') and incp):continue
  rows.append(z)
 return j({'workspace':ws(w),'channels':[ch(x) for x in rows],'read_state':[read_state_obj(c,req['u']['id'],x) for x in rows]})
@routes.post('/api/workspaces/{slug}/channels')
async def createch(req):
 b=await parse(req);c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 m=member(c,req['u']['id'],w['id'])
 if not m:return j({'error':'forbidden'},403)
 if m['role']=='guest' or (isinstance(b,dict) and bool(b.get('is_private',False)) and m['role'] not in ('owner','admin')):return j({'error':'forbidden'},403)
 if not isinstance(b,dict) or not isinstance(b.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b['name']) or (b.get('is_private') is not None and not isinstance(b.get('is_private'),bool)) or (b.get('topic') is not None and not isinstance(b.get('topic',''),str)) or len(b.get('topic') or '')>250:return j({'error':'invalid channel'},400)
 try:
  t=now();x=c.execute('insert into channels(workspace_id,name,is_private,topic,created_by,created_at) values(?,?,?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic') or '',req['u']['id'],t));cid=x.lastrowid;c.execute('insert into channel_members values(?,?,?)',(cid,req['u']['id'],t))
  return j({'channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
 except sqlite3.IntegrityError:return j({'error':'duplicate channel'},409)
@routes.post('/api/channels/{id:\d+}/join')
async def join(req):
 c=req['c'];r=c.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 if r['is_archived']:return j({'error':'archived'},423)
 w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
 cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(r['id'],req['u']['id'])).fetchone()
 if r['is_private']:
  return j({'channel':ch(r)}) if cm else j({'error':'forbidden'},403)
 wm=member(c,req['u']['id'],w['id'])
 if not wm and w['join_mode']!='open':return j({'error':'forbidden'},403)
 if wm and wm['role']=='guest':return j({'error':'forbidden'},403)
 if not wm:c.execute('insert into members values(?,?,?,?)',(w['id'],req['u']['id'],'member',now()))
 c.execute('insert or ignore into channel_members values(?,?,?)',(r['id'],req['u']['id'],now()));return j({'channel':ch(r)})
@routes.get('/api/channels/{id:\d+}/messages')
async def messages(req):
 c=req['c'];r,m=access(c,req['u']['id'],int(req.match_info['id']))
 if not r:return j({'error':'not found' if m is None else 'forbidden'},404 if m is None else 403)
 rawlim=req.query.get('limit','50')
 try:lim=50 if rawlim=='' else int(rawlim)
 except ValueError:return j({'error':'invalid limit'},400)
 if lim<1 or lim>200:return j({'error':'invalid limit'},400)
 cur=req.query.get('cursor'); last=None
 if cur:
  try:last=dec_cursor(cur,'m')
  except ValueError:return j({'error':'bad cursor'},400)
  if not c.execute('select 1 from messages where id=? and channel_id=?',(last,r['id'])).fetchone():return j({'error':'bad cursor'},400)
 args=[r['id']];sql='select * from messages where channel_id=? and parent_id is null and deleted=0 '
 if last is not None:sql+='and id<? ';args.append(last)
 sql+='order by id desc limit ?';args.append(lim+1)
 q=c.execute(sql,args).fetchall();more=len(q)>lim;q=q[:lim]
 return j({'messages':[msg(c,x) for x in q],'next_cursor':enc_cursor(q[-1]['id']) if more and q else None})
@routes.post('/api/channels/{id:\d+}/messages')
async def postmsg(req):
 b=await parse(req);c=req['c'];cid=int(req.match_info['id']);rawch=c.execute('select * from channels where id=?',(cid,)).fetchone()
 if rawch and rawch['is_archived'] and not (isinstance(b,dict) and b.get('body')=='/unarchive'):return j({'error':'archived'},423)
 r,m=access(c,req['u']['id'],cid,True)
 if not r and isinstance(b,dict) and b.get('body') in ('/archive','/unarchive'):
  r=rawch; m=member(c,req['u']['id'],r['workspace_id']) if r else None
 if not r:return j({'error':'not found' if m is None else 'forbidden'},404 if m is None else 403)
 if r['is_archived'] and not (isinstance(b,dict) and isinstance(b.get('body'),str) and b['body']=='/unarchive'):return j({'error':'archived'},423)
 if not isinstance(b,dict) or not isinstance(b.get('body'),str) or not b['body'].strip():return j({'error':'empty body'},400)
 if b.get('parent_id') is not None:
  pid=b.get('parent_id')
  if isinstance(pid,str) and pid.isdigit():pid=int(pid);b['parent_id']=pid
  if isinstance(pid,bool) or not isinstance(pid,int):return j({'error':'invalid parent'},400)
  parent=c.execute('select channel_id,deleted from messages where id=?',(pid,)).fetchone()
  if not parent:return j({'error':'invalid parent'},404)
  if parent['deleted']:return j({'error':'invalid parent'},404)
  if parent['channel_id']!=r['id']:return j({'error':'invalid parent'},400)
 ids=b.get('file_ids')
 if ids is None: ids=[]
 if not isinstance(ids,list) or len(set(map(str,ids)))!=len(ids):return j({'error':'invalid files'},400)
 norm=[]
 for fid in ids:
  if isinstance(fid,bool) or not (isinstance(fid,int) or (isinstance(fid,str) and fid.isdigit())):return j({'error':'invalid files'},400)
  norm.append(int(fid))
 for fid in norm:
  f=c.execute('select * from files where id=?',(fid,)).fetchone()
  if not f or f['uploader_id']!=req['u']['id'] or f['message_id'] is not None:return j({'error':'invalid files'},400)
 raw=b['body']
 if raw.startswith('/') and not raw.startswith('//'):
  if len(raw)>1 and raw[1].isspace():return j({'error':'unknown command'},400)
  parts=raw[1:].split(None,1); cmd=parts[0] if parts else ''; text=parts[1].strip() if len(parts)>1 else ''
  if cmd not in ('me','shrug','topic','invite','archive','unarchive'):return j({'error':'unknown command'},400)
  if cmd=='me' and not text:return j({'error':'empty command'},400)
  if cmd=='shrug':
   if not text:return_body='¯\\_(ツ)_/¯'
   else:return_body=text+' ¯\\_(ツ)_/¯'
   b['body']=return_body
  elif cmd in ('topic','invite','archive','unarchive'):
   w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone(); wm=member(c,req['u']['id'],w['id'])
   if cmd=='topic':
    if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(r['id'],req['u']['id'])).fetchone() and (not wm or wm['role']!='owner'):return j({'error':'forbidden'},403)
    if len(text)>250:return j({'error':'invalid topic'},400)
    c.execute('update channels set topic=? where id=?',(text,r['id'])); rr=c.execute('select * from channels where id=?',(r['id'],)).fetchone(); emit_event(c,r['id'],'channel.updated',{'channel':ch(rr)})
    return j({'message':None,'channel':ch(rr)},201)
   if cmd=='invite':
    if not re.fullmatch(r'@[A-Za-z0-9_]+',text):return j({'error':'invalid invite'},400)
    u=c.execute('select * from users where username=?',(text[1:],)).fetchone()
    if not u or not member(c,u['id'],w['id']):return j({'error':'invalid invite'},400)
    ins=c.execute('insert or ignore into channel_members values(?,?,?)',(r['id'],u['id'],now()))
    if ins.rowcount:emit_event(c,r['id'],'member.joined',{'user_id':u['id'],'user':user(u)})
    return j({'message':None,'channel':ch(r),'invited_user':user(u)},201)
   if not wm or wm['role']!='owner':return j({'error':'forbidden'},403)
   want=cmd=='unarchive'
   if bool(r['is_archived'])!=(not want):
    c.execute('update channels set is_archived=? where id=?',(int(not want),r['id']))
    rr=c.execute('select * from channels where id=?',(r['id'],)).fetchone();emit_event(c,r['id'],'channel.unarchived' if want else 'channel.archived',{'channel':ch(rr)});r=rr
   return j({'message':None,'channel':ch(r)},201)
 t=now();x=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(r['id'],req['u']['id'],b['body'],b.get('parent_id'),t));mid=x.lastrowid
 for pos,fid in enumerate(norm):c.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fid))
 for uid in resolve_mentions(c,r,req['u']['id'],b['body']):c.execute('insert or ignore into mentions values(?,?)',(mid,uid))
 z=c.execute('select * from messages where id=?',(mid,)).fetchone()
 mm=msg(c,z)
 emit_event(c,r['id'],'message.reply' if z['parent_id'] is not None else 'message.created',{'message':mm})
 return j({'message':mm},201)
@routes.patch('/api/messages/{id:\d+}')
async def edit(req):
 b=await parse(req);c=req['c'];r=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 ar=c.execute('select is_archived from channels where id=?',(r['channel_id'],)).fetchone()
 if ar and ar['is_archived']:return j({'error':'archived'},423)
 if r['deleted']:return j({'error':'deleted'},409)
 if r['author_id']!=req['u']['id']:return j({'error':'forbidden'},403)
 if not isinstance(b,dict) or not isinstance(b.get('body'),str) or not b['body'].strip():return j({'error':'invalid body'},400)
 c.execute('update messages set body=?,edited_at=? where id=?',(b['body'],now(),r['id']))
 emit_event(c,r['channel_id'],'message.updated',{'message':msg(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
 c.execute('delete from mentions where message_id=?',(r['id'],))
 chn=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 for uid in resolve_mentions(c,chn,req['u']['id'],b['body']):c.execute('insert or ignore into mentions values(?,?)',(r['id'],uid))
 return j({'message':msg(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
@routes.delete('/api/messages/{id:\d+}')
async def delete(req):
 c=req['c'];r=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 ar=c.execute('select is_archived from channels where id=?',(r['channel_id'],)).fetchone()
 if ar and ar['is_archived']:return j({'error':'archived'},423)
 if r['author_id']!=req['u']['id']:
  ow=c.execute('select w.owner_id from workspaces w join channels ch on ch.workspace_id=w.id where ch.id=?',(r['channel_id'],)).fetchone()
  if not ow or ow['owner_id']!=req['u']['id']:return j({'error':'forbidden'},403)
 c.execute('update messages set deleted=1,body=? where id=?',('',r['id']));emit_event(c,r['channel_id'],'message.deleted',{'message_id':r['id']});return j({'deleted':True})

def inv_obj(r):
 return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':int(r['created_by']),'created_at':r['created_at']}

@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
 b=await parse(req); c=req['c']; w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 caller=member(c,req['u']['id'],w['id'])
 if not caller or caller['role']!='owner':return j({'error':'forbidden'},403)
 if not isinstance(b,dict) or isinstance(b.get('new_owner_id'),bool) or not (isinstance(b.get('new_owner_id'),int) or (isinstance(b.get('new_owner_id'),str) and b['new_owner_id'].isdigit())):return j({'error':'invalid owner'},400)
 b['new_owner_id']=int(b['new_owner_id'])
 target=member(c,b['new_owner_id'],w['id'])
 if not target or target['role']!='admin':return j({'error':'invalid owner'},400)
 c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],req['u']['id']))
 c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],b['new_owner_id']))
 c.execute('update workspaces set owner_id=? where id=?',(b['new_owner_id'],w['id']))
 nw=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone()
 return j({'workspace':ws(nw),'member':member_obj(c,c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],b['new_owner_id'])).fetchone())})

def inv_access(c,req,slug):
 w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
 if not w:return None,None,None
 m=member(c,req['u']['id'],w['id'])
 return w,m,None

@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
 b=await parse(req); c=req['c']; w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 m=member(c,req['u']['id'],w['id'])
 if not m or m['role'] not in ('owner','admin'):return j({'error':'forbidden'},403)
 if not isinstance(b,dict):b={}
 for k in ('max_uses','expires_in_seconds'):
  if k in b and b[k] is not None and (isinstance(b[k],bool) or not isinstance(b[k],int) or (k=='max_uses' and b[k]<1)):return j({'error':'invalid invitation'},400)
 iid=b.get('invited_user_id'); un=b.get('invited_username')
 if isinstance(iid,str) and iid.isdigit(): iid=int(iid); b['invited_user_id']=iid
 if iid is not None and (isinstance(iid,bool) or not isinstance(iid,int)):return j({'error':'invalid invitation'},400)
 if un is not None and not isinstance(un,str):return j({'error':'invalid invitation'},400)
 iu=None
 if iid is not None: iu=c.execute('select * from users where id=?',(iid,)).fetchone()
 if un is not None:
  uu=c.execute('select * from users where username=?',(un,)).fetchone()
  if not uu:return j({'error':'not found'},404)
  if iu is not None and iu['id']!=uu['id']:return j({'error':'invalid invitation'},400)
  iu=uu
 if iid is not None and iu is None:return j({'error':'not found'},404)
 t=now(); exp=None
 if b.get('expires_in_seconds') is not None: exp=__import__('datetime').datetime.fromtimestamp(__import__('time').time()+b['expires_in_seconds'],__import__('datetime').timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
 code=secrets.token_hex(8); mx=1 if iu else (b.get('max_uses') or 1)
 c.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) values(?,?,?,?,?,?,?,?)',(code,w['id'],req['u']['id'],iu['id'] if iu else None,mx,0,exp,t))
 return j({'invitation':inv_obj(c.execute('select * from invitations where code=?',(code,)).fetchone())},201)

@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
 c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 m=member(c,req['u']['id'],w['id'])
 if not m or m['role'] not in ('owner','admin'):return j({'error':'forbidden'},403)
 import time
 rows=c.execute('select * from invitations where workspace_id=? and revoked=0 and uses<max_uses',(w['id'],)).fetchall()
 rows=[r for r in rows if not r['expires_at'] or time.time()<__import__('datetime').datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp()]
 return j({'invitations':[inv_obj(r) for r in rows]})

@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_inv(req):
 c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 m=member(c,req['u']['id'],w['id'])
 if not m or m['role'] not in ('owner','admin'):return j({'error':'forbidden'},403)
 r=c.execute('select * from invitations where code=? and workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
 if not r:return j({'error':'not found'},404)
 c.execute('update invitations set revoked=1 where code=?',(r['code'],));return j({'deleted':True})

@routes.post('/api/invitations/{code}/accept')
async def accept_inv(req):
 c=req['c'];r=c.execute('select * from invitations where code=?',(req.match_info['code'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 import time
 if r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] and time.time()>=__import__('datetime').datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp()):return j({'error':'not found'},404)
 if r['invited_user_id'] is not None and r['invited_user_id']!=req['u']['id']:return j({'error':'forbidden'},403)
 w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
 existing=member(c,req['u']['id'],w['id'])
 if existing:return j({'workspace':ws(w),'member':member_obj(c,existing)})
 cur=c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses',(r['code'],))
 if cur.rowcount!=1:return j({'error':'not found'},404)
 c.execute('insert or ignore into members values(?,?,?,?)',(w['id'],req['u']['id'],'member',now()))
 mm=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],req['u']['id'])).fetchone()
 return j({'workspace':ws(w),'member':member_obj(c,mm)})


@routes.patch('/api/channels/{id:\d+}')
async def patch_channel(req):
 c=req['c'];r=c.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 if r['is_archived']:return j({'error':'archived'},423)
 w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone();m=member(c,req['u']['id'],w['id']);cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(r['id'],req['u']['id'])).fetchone()
 if not cm and (not m or m['role']!='owner'):return j({'error':'forbidden'},403)
 b=await parse(req)
 if not isinstance(b,dict):return j({'error':'invalid body'},400)
 if 'topic' in b and (b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250):return j({'error':'invalid topic'},400)
 if 'topic' in b:c.execute('update channels set topic=? where id=?',(b['topic'],r['id']))
 return j({'channel':ch(c.execute('select * from channels where id=?',(r['id'],)).fetchone())})
@routes.post('/api/channels/{id:\d+}/leave')
async def leave(req):
 c=req['c'];r=c.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 c.execute('delete from channel_members where channel_id=? and user_id=?',(r['id'],req['u']['id']));return j({'channel':ch(r)})
@routes.get('/api/channels/{id:\d+}/members')
async def channel_members(req):
 c=req['c'];r=c.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 rr,m=access(c,req['u']['id'],r['id'])
 cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(r['id'],req['u']['id'])).fetchone()
 if not rr or (m and m['role']=='guest' and not cm):return j({'error':'forbidden'},403)
 return j({'members':[user(x) for x in c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=? order by u.id',(r['id'],)).fetchall()]})
async def archive_set(req,val):
 c=req['c'];r=c.execute('select * from channels where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone();m=member(c,req['u']['id'],w['id'])
 if not m or m['role']!='owner':return j({'error':'forbidden'},403)
 c.execute('update channels set is_archived=? where id=?',(val,r['id']));return j({'channel':ch(c.execute('select * from channels where id=?',(r['id'],)).fetchone())})
@routes.post('/api/channels/{id:\d+}/archive')
async def archive(req):return await archive_set(req,1)
@routes.post('/api/channels/{id:\d+}/unarchive')
async def unarchive(req):return await archive_set(req,0)


def reaction_list(c,mid):
 out=[]
 for x in c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(mid,)).fetchall():
  z=next((q for q in out if q['emoji']==x['emoji']),None)
  if z is None:z={'emoji':x['emoji'],'count':0,'user_ids':[]};out.append(z)
  z['user_ids'].append(int(x['user_id']));z['count']=len(z['user_ids'])
 return out
@routes.post('/api/messages/{id:\d+}/reactions')
async def add_reaction(req):
 c=req['c'];r=c.execute('select * from messages where id=? and deleted=0',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 q=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if q['is_archived']:return j({'error':'archived'},423)
 rr,m=access(c,req['u']['id'],q['id'])
 if not rr:return j({'error':'forbidden'},403)
 b=await parse(req)
 if not isinstance(b,dict) or not isinstance(b.get('emoji'),str) or not b['emoji']:return j({'error':'invalid emoji'},400)
 before=c.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['u']['id'],b['emoji'])).fetchone()
 c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],req['u']['id'],b['emoji']))
 reactions=reaction_list(c,r['id'])
 if not before:emit_event(c,r['channel_id'],'reaction.added',{'message_id':r['id'],'emoji':b['emoji'],'user_id':req['u']['id'],'reactions':reactions})
 return j({'reactions':reactions})
@routes.delete('/api/messages/{id:\d+}/reactions/{emoji}')
async def remove_reaction(req):
 c=req['c'];r=c.execute('select * from messages where id=? and deleted=0',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 q=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if q['is_archived']:return j({'error':'archived'},423)
 rr,m=access(c,req['u']['id'],q['id'])
 if not rr:return j({'error':'forbidden'},403)
 cur=c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['u']['id'],req.match_info['emoji']))
 reactions=reaction_list(c,r['id'])
 if cur.rowcount:emit_event(c,r['channel_id'],'reaction.removed',{'message_id':r['id'],'emoji':req.match_info['emoji'],'user_id':req['u']['id'],'reactions':reactions})
 return j({'reactions':reactions})
@routes.post('/api/dms')
async def create_dm(req):
 b=await parse(req);c=req['c']
 if not isinstance(b,dict) or isinstance(b.get('user_id'),bool) or not (isinstance(b.get('user_id'),int) or (isinstance(b.get('user_id'),str) and b['user_id'].isdigit())):return j({'error':'invalid user_id'},400)
 tid=int(b['user_id'])
 if tid==req['u']['id']:return j({'error':'invalid user_id'},400)
 if not c.execute('select id from users where id=?',(tid,)).fetchone():return j({'error':'not found'},404)
 lo,hi=sorted((req['u']['id'],tid));name=f'dm:{lo}:{hi}'
 old=c.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
 if old:return j({'channel_id':int(old['id'])})
 common=c.execute('select min(w.id) from workspaces w join members a on a.workspace_id=w.id and a.user_id=? join members b on b.workspace_id=w.id and b.user_id=?',(req['u']['id'],tid)).fetchone()[0] or 0
 t=now();x=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,created_by,created_at) values(?,?,?,?,?,?,?)',(common,name,1,1,'',req['u']['id'],t));cid=x.lastrowid
 c.execute('insert into channel_members values(?,?,?)',(cid,req['u']['id'],t));c.execute('insert into channel_members values(?,?,?)',(cid,tid,t))
 return j({'channel_id':int(cid)})


@routes.post('/api/files')
async def upload_file(req):
 if not req.content_type.startswith('multipart/form-data'):return j({'error':'multipart required'},400)
 try: form=await req.post()
 except Exception:return j({'error':'invalid upload'},400)
 f=form.get('file')
 if not isinstance(f,web.FileField):return j({'error':'file required'},400)
 data=f.file.read()
 if len(data)>10485760:return j({'error':'file too large'},413)
 c=req['c'];cur=c.execute('insert into files(uploader_id,filename,content_type,size,created_at) values(?,?,?,?,?)',(req['u']['id'],f.filename or '',f.content_type or 'application/octet-stream',len(data),now()))
 fid=cur.lastrowid
 os.makedirs('/app/data/files',exist_ok=True)
 with open(f'/app/data/files/{fid}','wb') as out:out.write(data)
 return j({'file':file_obj(c.execute('select * from files where id=?',(fid,)).fetchone())},201)
def file_allowed(c,uid,r):
 if r['uploader_id']==uid:return True
 if r['message_id'] is None:
  return c.execute('''select 1 from members a
    join members b on b.workspace_id=a.workspace_id
    where a.user_id=? and b.user_id=? limit 1''',
    (uid,r['uploader_id'])).fetchone() is not None
 m=c.execute('select channel_id from messages where id=? and deleted=0',(r['message_id'],)).fetchone()
 if not m:return False
 q,_=access(c,uid,m['channel_id'])
 return q is not None
@routes.get('/api/files/{id:\\d+}')
async def get_file(req):
 r=req['c'].execute('select * from files where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 if not file_allowed(req['c'],req['u']['id'],r):return j({'error':'forbidden'},403)
 return j({'file':file_obj(r)})
@routes.get('/api/files/{id:\\d+}/download')
async def download_file(req):
 r=req['c'].execute('select * from files where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 if not file_allowed(req['c'],req['u']['id'],r):return j({'error':'forbidden'},403)
 import string
 name=''.join(x if 32<=ord(x)<=126 and x not in '"\\' else '_' for x in r['filename'])
 try:data=open(f"/app/data/files/{r['id']}","rb").read()
 except FileNotFoundError:return j({'error':'not found'},404)
 return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':f'attachment; filename="{name}"'})
@routes.patch('/api/users/me')
async def patch_me(req):
 b=await parse(req);c=req['c']
 if not isinstance(b,dict):return j({'error':'invalid body'},400)
 vals=[];args=[];limits={'display_name':80,'status_text':100,'status_emoji':64,'avatar_url':500}
 for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
  if k not in b:continue
  v=b[k]
  if not isinstance(v,str):return j({'error':'invalid profile'},400)
  if k=='display_name' and (not v.strip() or len(v)>80):return j({'error':'invalid profile'},400)
  if k!='timezone' and len(v)>limits[k]:return j({'error':'invalid profile'},400)
  if k=='timezone':
   try:
    import zoneinfo
    zoneinfo.ZoneInfo(v)
   except Exception:return j({'error':'invalid profile'},400)
  vals.append(k+'=?');args.append(v)
 if vals:
  c.execute('update users set '+','.join(vals)+' where id=?',args+[req['u']['id']])
  uu=user(c.execute('select * from users where id=?',(req['u']['id'],)).fetchone())
  c.execute('insert into profile_events(payload,created_at) values(?,?)',(json.dumps({'type':'user.updated','user':uu}),now()))
 return j({'user':user(c.execute('select * from users where id=?',(req['u']['id'],)).fetchone())})
@routes.get('/api/messages/{id:\\d+}/replies')
async def replies(req):
 c=req['c'];parent=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not parent or parent['deleted']:return j({'error':'not found'},404)
 r,m=access(c,req['u']['id'],parent['channel_id'])
 if not r:return j({'error':'forbidden'},403)
 try: lim=50 if req.query.get('limit','50')=='' else int(req.query.get('limit','50'))
 except ValueError:return j({'error':'invalid limit'},400)
 if lim<1 or lim>200:return j({'error':'invalid limit'},400)
 cur=req.query.get('cursor');last=None
 if cur:
  try:last=dec_cursor(cur)
  except Exception:return j({'error':'bad cursor'},400)
 args=[parent['id']];sql='select * from messages where parent_id=? and deleted=0 '
 if last is not None:sql+='and id>? ';args.append(last)
 sql+='order by id asc limit ?';args.append(lim+1)
 q=c.execute(sql,args).fetchall();more=len(q)>lim;q=q[:lim]
 return j({'replies':[msg(c,x) for x in q],'next_cursor':enc_cursor(q[-1]['id']) if more and q else None})
@routes.post('/api/messages/{id:\d+}/pin')
async def pin(req):
 c=req['c'];r=c.execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not r:return j({'error':'not found'},404)
 chn=c.execute('select is_archived from channels where id=?',(r['channel_id'],)).fetchone()
 if not chn:return j({'error':'not found'},404)
 if chn['is_archived']:return j({'error':'archived'},423)
 if r['deleted']:return j({'error':'not found'},404)
 q,m=access(c,req['u']['id'],r['channel_id'])
 if not q:return j({'error':'forbidden'},403)
 old=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
 if not old:c.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],r['channel_id'],req['u']['id'],now()))
 z=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
 return j({'pin':{'message_id':r['id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}})
@routes.delete('/api/messages/{id:\d+}/pin')
async def unpin(req):
 c=req['c'];r=req['c'].execute('select * from messages where id=?',(req.match_info['id'],)).fetchone()
 if not r or r['deleted']:return j({'error':'not found'},404)
 chn=c.execute('select is_archived from channels where id=?',(r['channel_id'],)).fetchone()
 if chn and chn['is_archived']:return j({'error':'archived'},423)
 q,m=access(c,req['u']['id'],r['channel_id'])
 if not q:return j({'error':'forbidden'},403)
 c.execute('delete from pins where message_id=?',(r['id'],));return j({'unpinned':True})
@routes.get('/api/channels/{id:\\d+}/pins')
async def pins(req):
 c=req['c'];r,m=access(c,req['u']['id'],int(req.match_info['id']))
 if not r:return j({'error':'not found' if m is None else 'forbidden'},404 if m is None else 403)
 try:lim=50 if req.query.get('limit','50')=='' else int(req.query.get('limit','50'))
 except ValueError:return j({'error':'invalid limit'},400)
 if lim<1 or lim>200:return j({'error':'invalid limit'},400)
 cur=req.query.get('cursor');after=None
 if cur:
  try:after=dec_cursor(cur,'p')
  except Exception:return j({'error':'bad cursor'},400)
 args=[r['id']];sql='select p.id,p.pinned_by,p.pinned_at,p.message_id from pins p join messages m on m.id=p.message_id where p.channel_id=? and m.deleted=0 '
 if after is not None:sql+='and p.id<? ';args.append(after)
 sql+='order by p.id desc limit ?';args.append(lim+1)
 rows=c.execute(sql,args).fetchall();more=len(rows)>lim;rows=rows[:lim];out=[]
 for x in rows:
  mr=c.execute('select * from messages where id=?',(x['message_id'],)).fetchone()
  if mr:out.append({'message':msg(c,mr),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at'],'message_id':x['message_id']})
 return j({'pins':out,'next_cursor':enc_cursor(rows[-1]['id'],'p') if more and rows else None})



def group_obj(c,r):
 ids=[int(x['user_id']) for x in c.execute('select user_id from group_members where group_id=? order by rowid',(r['id'],)).fetchall()]
 return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':ids}
def get_group(c,wid,h): return c.execute('select * from groups where workspace_id=? and handle=?',(wid,h)).fetchone()
def valid_group_ids(c,wid,ids):
 if ids is None:return []
 if not isinstance(ids,list):return None
 out=[]
 for x in ids:
  if isinstance(x,bool) or not (isinstance(x,int) or (isinstance(x,str) and x.isdigit())):return None
  x=int(x)
  if not member(c,x,wid):return None
  if x not in out:out.append(x)
 return out
@routes.get('/api/workspaces/{slug}/groups')
async def groups_list(req):
 c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 if not member(c,req['u']['id'],w['id']):return j({'error':'forbidden'},403)
 return j({'groups':[group_obj(c,x) for x in c.execute('select * from groups where workspace_id=? order by id',(w['id'],)).fetchall()]})
@routes.post('/api/workspaces/{slug}/groups')
async def group_create(req):
 b=await parse(req);c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 if not member(c,req['u']['id'],w['id']):return j({'error':'forbidden'},403)
 if not isinstance(b,dict) or not isinstance(b.get('handle'),str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',b['handle']) or b['handle'] in ('channel','here'):return j({'error':'invalid group'},400)
 name=b.get('name') if 'name' in b and b.get('name') is not None else b['handle']
 if not isinstance(name,str) or not name.strip() or len(name)>80:return j({'error':'invalid group'},400)
 ids=valid_group_ids(c,w['id'],b.get('user_ids'))
 if ids is None:return j({'error':'invalid group'},400)
 if get_group(c,w['id'],b['handle']):return j({'error':'duplicate group'},409)
 t=now();x=c.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],b['handle'],name,req['u']['id'],t));gid=x.lastrowid
 for uid in ids:c.execute('insert into group_members values(?,?)',(gid,uid))
 return j({'group':group_obj(c,c.execute('select * from groups where id=?',(gid,)).fetchone())},201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def group_patch(req):
 b=await parse(req);c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 g=get_group(c,w['id'],req.match_info['handle'])
 if not g:return j({'error':'not found'},404)
 if g['created_by']!=req['u']['id'] and w['owner_id']!=req['u']['id']:return j({'error':'forbidden'},403)
 if not isinstance(b,dict):return j({'error':'invalid group'},400)
 name=b.get('name',g['name'])
 if not isinstance(name,str) or not name.strip() or len(name)>80:return j({'error':'invalid group'},400)
 ids=valid_group_ids(c,w['id'],b.get('user_ids',None)) if 'user_ids' in b else None
 if 'user_ids' in b and ids is None:return j({'error':'invalid group'},400)
 c.execute('update groups set name=? where id=?',(name,g['id']))
 if 'user_ids' in b:
  c.execute('delete from group_members where group_id=?',(g['id'],))
  for uid in ids:c.execute('insert into group_members values(?,?)',(g['id'],uid))
 return j({'group':group_obj(c,c.execute('select * from groups where id=?',(g['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def group_delete(req):
 c=req['c'];w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:return j({'error':'not found'},404)
 g=get_group(c,w['id'],req.match_info['handle'])
 if g and g['created_by']!=req['u']['id'] and w['owner_id']!=req['u']['id']:return j({'error':'forbidden'},403)
 if g:c.execute('delete from groups where id=?',(g['id'],))
 return j({'deleted':True})
def resolve_mentions(c,channel,author,body):
 out=[]
 toks=re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body)
 for tok in toks:
  ids=[]
  g=c.execute('select * from groups where workspace_id=? and handle=?',(channel['workspace_id'],tok)).fetchone()
  if g:
   ids=[x['user_id'] for x in c.execute('select gm.user_id from group_members gm join channel_members cm on cm.user_id=gm.user_id where gm.group_id=? and cm.channel_id=? order by gm.rowid',(g['id'],channel['id'])).fetchall()]
  elif tok.split('-',1)[0]=='channel':
   q='select user_id from channel_members where channel_id=? order by rowid'
   ids=[x['user_id'] for x in c.execute(q,(channel['id'],)).fetchall()]
  elif tok.split('-',1)[0]=='here':
   ids=[x['user_id'] for x in c.execute('select distinct cm.user_id from channel_members cm join presence p on p.user_id=cm.user_id where cm.channel_id=? order by cm.rowid',(channel['id'],)).fetchall()]
  else:
   u=c.execute('select id from users where username=?',(tok.split('-',1)[0],)).fetchone()
   if u and member(c,u['id'],channel['workspace_id']):ids=[u['id']]
  for uid in ids:
   if uid!=author and uid not in out:out.append(uid)
 return out


def read_state_obj(c,uid,r):
 x=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid,r['id'])).fetchone()
 last=int(x['last_read_event_id']) if x else 0
 rows=c.execute("select event_id,payload from events where channel_id=? and event_id>? and kind in ('message.created','message.reply') order by event_id",(r['id'],last)).fetchall()
 unread=0
 for e in rows:
  try:
   mid=json.loads(e['payload']).get('message',{}).get('id')
   if mid and c.execute('select 1 from messages where id=? and deleted=0',(mid,)).fetchone():unread+=1
  except Exception: pass
 mentions=c.execute('select count(distinct m.id) from messages m join mentions n on n.message_id=m.id where m.channel_id=? and n.user_id=? and m.author_id!=? and m.deleted=0',(r['id'],uid,uid)).fetchone()[0]
 return {'channel_id':r['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}

@routes.get('/api/channels/{id:\d+}/read')
async def get_read(req):
 c=req['c'];r,m=access(c,req['u']['id'],int(req.match_info['id']))
 if not r:return j({'error':'not found' if m is None else 'forbidden'},404 if m is None else 403)
 return j({'read_state':read_state_obj(c,req['u']['id'],r)})
@routes.post('/api/channels/{id:\d+}/read')
async def post_read(req):
 c=req['c'];r,m=access(c,req['u']['id'],int(req.match_info['id']))
 if not r:return j({'error':'not found' if m is None else 'forbidden'},404 if m is None else 403)
 b=await parse(req)
 if not isinstance(b,dict) or isinstance(b.get('last_read_event_id'),bool) or not isinstance(b.get('last_read_event_id'),int) or b['last_read_event_id']<0:return j({'error':'invalid read state'},400)
 x=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(req['u']['id'],r['id'])).fetchone();v=max(int(x[0]) if x else 0,b['last_read_event_id'])
 c.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(req['u']['id'],r['id'],v))
 return await get_read(req)
@routes.get('/api/search')
async def search(req):
 q=req.query.get('q','').strip()
 if not q:return j({'error':'missing q'},400)
 rawlim=req.query.get('limit','50')
 try:lim=50 if rawlim=='' else int(rawlim)
 except ValueError:return j({'error':'invalid limit'},400)
 if lim<1 or lim>200:return j({'error':'invalid limit'},400)
 cur=req.query.get('cursor'); before=None
 if cur:
  try:before=dec_cursor(cur,'s')
  except Exception:return j({'error':'bad cursor'},400)
 c=req['c']; wid=req.query.get('workspace_id')
 if wid is not None:
  if not wid.isdigit():return j({'error':'bad workspace_id'},400)
  wid=int(wid)
 rows=[]
 for x in c.execute('select m.*,ch.workspace_id from messages m join channels ch on ch.id=m.channel_id where m.deleted=0 order by m.id desc').fetchall():
  if before is not None and x['id']>=before:continue
  if wid is not None and x['workspace_id']!=wid:continue
  if q.casefold() not in x['body'].casefold():continue
  rr,mm=access(c,req['u']['id'],x['channel_id'])
  if rr:rows.append(x)
  if len(rows)>lim:break
 more=len(rows)>lim
 rows=rows[:lim]
 return j({'results':[msg(c,x) for x in rows],'next_cursor':enc_cursor(rows[-1]['id'],'s') if more and rows else None})

app=web.Application(middlewares=[mw],client_max_size=67108864)
app.add_routes(routes)
app.router.add_get('/api/ws',ws_handler)
async def index(req):
 try:
  return web.Response(text=open('/app/static/index.html').read(),content_type='text/html')
 except FileNotFoundError:
  return web.Response(text='Huddle',content_type='text/html')
app.router.add_get('/',index)
app.router.add_static('/static','/app/static',show_index=False)
async def main():
 runner=web.AppRunner(app); await runner.setup()
 site=web.TCPSite(runner,'127.0.0.1',PORT); await site.start()
 await asyncio.Event().wait()
if __name__=='__main__': asyncio.run(main())

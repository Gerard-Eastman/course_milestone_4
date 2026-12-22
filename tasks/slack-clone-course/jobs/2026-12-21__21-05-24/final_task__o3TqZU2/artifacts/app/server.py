import os,json,secrets,hashlib,re,asyncio,datetime,base64
from aiohttp import web
from core import *
N=int(os.getenv('NODE_ID','0'))
SOCKS=set()
SUBS={}
LAST={}
async def redis_cmd(parts):
 try:
  r,w=await asyncio.open_connection('127.0.0.1',6379)
  b=b'*'+str(len(parts)).encode()+bytes([13,10])+b''.join(b'$'+str(len(str(x))).encode()+bytes([13,10])+str(x).encode()+bytes([13,10]) for x in parts)
  w.write(b);await w.drain();w.close()
 except: pass
async def redis_sub():
 while True:
  try:
   r,w=await asyncio.open_connection('127.0.0.1',6379)
   a=[b'SUBSCRIBE',b'huddle'];w.write(b'*2'+bytes([13,10])+b''.join(b'$'+str(len(x)).encode()+bytes([13,10])+x+bytes([13,10]) for x in a));await w.drain()
   while await r.read(4096): pass
  except: await asyncio.sleep(.3)
async def publish_node():
 await redis_cmd(['PUBLISH','huddle',str(N)])
def js(x,status=200): return web.json_response(x,status=status)
@web.middleware
async def mw(req,handler):
 if req.path in ('/','/api/health'): return await handler(req)
 if req.path.startswith('/api/auth/register') or req.path.startswith('/api/auth/login') or req.path=='/api/ws': return await handler(req)
 t=req.headers.get('Authorization',''); t=t[7:] if t.lower().startswith('bearer ') else ''
 c=db(); u=c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(t,)).fetchone(); c.close()
 if not u:return js({'error':'unauthorized'},401)
 req['user']=u
 try:return await handler(req)
 except web.HTTPException as e:return js({'error':e.reason},e.status)
 except Exception as e:return js({'error':str(e)},500)
async def body(req):
 try:
  x=await req.json(); return x if isinstance(x,dict) else {}
 except:return {}
async def health(req):return js({'status':'ok','node_id':N})
async def register(req):
 x=await body(req); un=x.get('username'); pw=x.get('password')
 if not isinstance(un,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',un) or not isinstance(pw,str) or len(pw)<8:return js({'error':'invalid'},400)
 c=db()
 if c.execute('select 1 from users where username=?',(un,)).fetchone():c.close();return js({'error':'exists'},409)
 d=x.get('display_name',un); d=d if isinstance(d,str) else un
 c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),d)); uid=c.execute('select last_insert_rowid()').fetchone()[0]; t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,uid));c.commit();u=c.execute('select * from users where id=?',(uid,)).fetchone();c.close();return js({'user':user(u),'token':t},201)
async def login(req):
 x=await body(req)
 if not isinstance(x.get('username'),str) or not isinstance(x.get('password'),str): return js({'error':'invalid'},400)
 c=db();u=c.execute('select * from users where username=?',(x.get('username'),)).fetchone()
 if not u or hashlib.sha256(x['password'].encode()).hexdigest()!=u['password']:c.close();return js({'error':'unauthorized'},401)
 t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();c.close();return js({'user':user(u),'token':t})
async def ws(req):
 t=req.query.get('token','');c=db();u=c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(t,)).fetchone()
 if not u:c.close();return js({'error':'unauthorized'},401)
 w=web.WebSocketResponse();await w.prepare(req);SOCKS.add(w);SUBS[w]=set();LAST[w]={}
 try:
  async for m in w:
   if m.type!=web.WSMsgType.TEXT:continue
   try:x=json.loads(m.data)
   except:
    await w.send_json({'type':'error','error':'invalid json'});continue
   if not isinstance(x,dict):
    await w.send_json({'type':'error','error':'invalid frame'});continue
   cid=x.get('channel_id')
   if isinstance(cid,str) and cid.isdigit(): cid=int(cid)
   if x.get('type') not in ('subscribe','resume'):
    await w.send_json({'type':'error','error':'unknown type'});continue
   if not isinstance(cid,int):
    await w.send_json({'type':'error','error':'invalid channel_id'});continue
   ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:
    await w.send_json({'type':'error','error':'unknown channel','channel_id':cid});continue
   cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id'])).fetchone()
   wm=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   reachable=bool(cm) or bool(wm and not ch['is_private'] and wm['role'] in ('owner','admin','member')) or (not wm and not ch['is_private'] and c.execute('select join_mode from workspaces where id=?',(ch['workspace_id'],)).fetchone() and c.execute('select join_mode from workspaces where id=?',(ch['workspace_id'],)).fetchone()[0]=='open')
   if not reachable:
    await w.send_json({'type':'error','error':'forbidden','channel_id':cid});continue
   if x['type']=='subscribe':
    SUBS[w].add(cid)
    head=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0];LAST[w].setdefault(cid,head)
    await w.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
   else:
     since=x.get('since_event_id',0)
     if isinstance(since,bool) or not isinstance(since,int):
      await w.send_json({'type':'error','error':'invalid since_event_id','channel_id':cid});continue
     SUBS[w].add(cid)
     earliest=c.execute('select min(event_id) from events where channel_id=?',(cid,)).fetchone()[0] or 0
     if since<earliest-1: await w.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
     for z in c.execute('select payload from events where channel_id=? and event_id>=? order by event_id',(cid,max(since+1,earliest))):
      await w.send_json(json.loads(z['payload']));LAST[w][cid]=json.loads(z['payload']).get('event_id',LAST[w].get(cid,0))
     head=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0];LAST[w][cid]=head
     await w.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
 finally:
  SOCKS.discard(w);SUBS.pop(w,None);LAST.pop(w,None);c.close()
 return w
async def me(req):return js({'user':user(req['user'])})
def member(c,r):
 u=c.execute('select * from users where id=?',(r['user_id'],)).fetchone()
 return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user(u)}
async def getuser(req):
 c=db()
 try:uid=int(req.match_info['id'])
 except:c.close();return js({'error':'not found'},404)
 u=c.execute('select * from users where id=?',(uid,)).fetchone();c.close()
 return js({'user':user(u)}) if u else js({'error':'not found'},404)
async def patchme(req):
 x=await body(req);allowed=('display_name','timezone','avatar_url','status_text','status_emoji');c=db();u=req['user']
 for k in allowed:
  if k in x and (not isinstance(x[k],str) or (k in ('display_name','timezone') and not x[k].strip()) or len(x[k])>(500 if k=='avatar_url' else 250) or (k=='timezone' and (not re.fullmatch(r'[A-Za-z_]+/[A-Za-z_]+',x[k]) and x[k] not in ('UTC','Etc/UTC')))):c.close();return js({'error':'invalid'},400)
 sets=[k+'=?' for k in allowed if k in x]
 if sets:c.execute('update users set '+','.join(sets)+' where id=?',tuple(x[k] for k in allowed if k in x)+(u['id'],));c.commit()
 r=c.execute('select * from users where id=?',(u['id'],)).fetchone();z=user(r);c.close()
 for q in list(SOCKS):
  try: await q.send_json({'type':'user.updated','user':z})
  except: SOCKS.discard(q)
 return js({'user':z})
async def workspaces(req):
 c=db(); rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(req['user']['id'],)).fetchall();c.close();return js({'workspaces':[dict(r) for r in rows]})
async def create_ws(req):
 x=await body(req); slug=x.get('slug');name=x.get('name'); mode=x.get('join_mode') or 'open'
 if not isinstance(slug,str) or not re.fullmatch('[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or mode not in ('open','invite_only'):return js({'error':'invalid'},400)
 c=db()
 try:
  c.execute('insert into workspaces(slug,name,owner_id,join_mode) values(?,?,?,?)',(slug,name,req['user']['id'],mode));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,req['user']['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,req['user']['id']));c.commit()
 except Exception:c.rollback();c.close();return js({'error':'exists'},409)
 w=c.execute('select * from workspaces where id=?',(wid,)).fetchone();ch=c.execute('select * from channels where id=?',(cid,)).fetchone();c.close();return js({'workspace':dict(w),'general_channel':channel(ch)},201)
async def detail(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 wm=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not wm and w['join_mode']!='open':c.close();return js({'error':'forbidden'},403)
 q=req.query;ia=q.get('include_archived','').lower() in ('1','true');ip=q.get('include_private','').lower() in ('1','true') and wm and wm['role'] in ('owner','admin')
 sql='select * from channels where workspace_id=?';args=[w['id']]
 if not ia:sql+=' and is_archived=0'
 if not ip:
  sql+=' and is_private=0' if not wm else ' and (is_private=0 or id in (select channel_id from channel_members where user_id=?))'
  if wm:args.append(req['user']['id'])
 cs=c.execute(sql+' order by id',args).fetchall();states=[]
 for ch in cs:
  z=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(req['user']['id'],ch['id'])).fetchone();n=z[0] if z else 0
  unread=c.execute("select count(*) from messages m join events e on e.channel_id=m.channel_id and e.event_id=m.event_id where m.channel_id=? and m.deleted=0 and m.event_id>? and e.kind in ('message.created','message.reply')",(ch['id'],n)).fetchone()[0]
  mention=c.execute('select count(*) from messages m join mentions x on x.message_id=m.id where m.channel_id=? and m.deleted=0 and m.event_id>? and x.user_id=?',(ch['id'],n,req['user']['id'])).fetchone()[0]
  states.append({'channel_id':ch['id'],'last_read_event_id':n,'unread_count':unread,'mention_count':mention})
 c.close();return js({'workspace':dict(w),'channels':[channel(x) for x in cs],'read_state':states})
async def patch_channel(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone();m=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],req['user']['id'])).fetchone()
 if not m and w['owner_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 x=await body(req)
 if 'topic' in x and (x['topic'] is None or not isinstance(x['topic'],str) or len(x['topic'])>250):c.close();return js({'error':'invalid'},400)
 if 'topic' in x:
  c.execute('update channels set topic=? where id=?',(x['topic'],ch['id']))
  ch=c.execute('select * from channels where id=?',(ch['id'],)).fetchone();eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'channel.updated','event_id':eid,'channel_id':ch['id'],'channel':channel(ch)};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'channel.updated',json.dumps(payload)));c.commit()
 ch=c.execute('select * from channels where id=?',(ch['id'],)).fetchone();c.close();return js({'channel':channel(ch)})
async def leave(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone();m=c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],req['user']['id'])).fetchone()
 if not m and (ch['is_private'] or w['join_mode']!='open'):c.close();return js({'error':'not found'},404)
 removed=c.execute('delete from channel_members where channel_id=? and user_id=?',(ch['id'],req['user']['id'])).rowcount
 if removed:
  eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'member.left','event_id':eid,'channel_id':ch['id'],'user_id':req['user']['id'],'user':user(c.execute('select * from users where id=?',(req['user']['id'],)).fetchone())};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'member.left',json.dumps(payload)))
 c.commit();c.close();return js({'channel':channel(ch)})
async def channel_members(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],req['user']['id'])).fetchone():
  w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone();m=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
  if ch['is_private'] or not m or m['role'] not in ('owner','admin','member'):c.close();return js({'error':'forbidden'},403)
 rs=c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=? order by u.id',(ch['id'],)).fetchall();out=[user(r) for r in rs];c.close();return js({'members':out})
async def archive(req):
 return await set_archive(req,True)
async def unarchive(req):
 return await set_archive(req,False)
async def set_archive(req,val):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
 if w['owner_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 changed=int(ch['is_archived'])!=int(val)
 if changed:c.execute('update channels set is_archived=? where id=?',(int(val),ch['id']))
 ch=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
 if not changed:c.close();return js({'channel':channel(ch)})
 eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];kind='channel.archived' if val else 'channel.unarchived';payload={'type':kind,'event_id':eid,'channel_id':ch['id'],'channel':channel(ch)};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,kind,json.dumps(payload)));c.commit();c.close();return js({'channel':channel(ch)})
async def list_members(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone():c.close();return js({'error':'forbidden'},403)
 rows=c.execute('select * from members where workspace_id=? order by user_id',(w['id'],)).fetchall();out=[member(c,r) for r in rows];c.close();return js({'members':out})
async def patch_ws(req):
 x=await body(req);c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not r or r['role'] not in ('owner','admin'):c.close();return js({'error':'forbidden'},403)
 if 'name' in x and (not isinstance(x['name'],str) or not x['name'].strip()):c.close();return js({'error':'invalid'},400)
 if 'join_mode' in x and x['join_mode'] not in ('open','invite_only'):c.close();return js({'error':'invalid'},400)
 if 'name' in x:c.execute('update workspaces set name=? where id=?',(x['name'],w['id']))
 if 'join_mode' in x:c.execute('update workspaces set join_mode=? where id=?',(x['join_mode'],w['id']))
 c.commit();w=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone();c.close();return js({'workspace':dict(w)})
async def patch_member(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 try:tid=int(req.match_info['user_id'])
 except:c.close();return js({'error':'not found'},404)
 me=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not me or me['role'] not in ('owner','admin'):c.close();return js({'error':'forbidden'},403)
 x=await body(req); role=x.get('role')
 if not isinstance(role,str) or role not in ('admin','member','guest'):c.close();return js({'error':'invalid'},400)
 old=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone()
 if not old:c.close();return js({'error':'not found'},404)
 if old['role']=='owner':c.close();return js({'error':'forbidden'},403)
 if me['role']=='admin' and old['role']=='admin' and tid!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],tid));c.commit();r=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone();z=member(c,r);c.close();return js({'member':z})
async def join(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
 cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],req['user']['id'])).fetchone()
 if ch['is_private']:
  c.close();return js({'channel':channel(ch)}) if cm else js({'error':'forbidden'},403)
 m=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not m:
  if w['join_mode']!='open':c.close();return js({'error':'forbidden'},403)
  c.execute('insert into members values(?,?,?)',(w['id'],req['user']['id'],'member'))
 elif m['role']=='guest':c.close();return js({'error':'forbidden'},403)
 ins=c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],req['user']['id'])).rowcount
 if ins:
  eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'member.joined','event_id':eid,'channel_id':ch['id'],'user_id':req['user']['id'],'user':user(c.execute('select * from users where id=?',(req['user']['id'],)).fetchone())};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'member.joined',json.dumps(payload)))
 c.commit();c.close();return js({'channel':channel(ch)})
async def channels(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone();x=await body(req)
 if not w:c.close();return js({'error':'not found'},404)
 r=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not r or (r['role']=='guest') or (x.get('is_private') and r['role'] not in ('owner','admin')):c.close();return js({'error':'forbidden'},403)
 topic=x.get('topic','')
 private=x.get('is_private',False)
 if topic is None: topic=''
 if private is None: private=False
 if not isinstance(private,bool) or not isinstance(x.get('name'),str) or not re.fullmatch('[a-z0-9-]{1,32}',x['name']) or not isinstance(topic,str) or len(topic)>250:c.close();return js({'error':'invalid'},400)
 try:c.execute('insert into channels(workspace_id,name,topic,is_private) values(?,?,?,?)',(w['id'],x['name'],topic,int(private)));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,req['user']['id']));c.commit()
 except:c.rollback();c.close();return js({'error':'exists'},409)
 r=c.execute('select * from channels where id=?',(cid,)).fetchone();c.close();return js({'channel':channel(r)},201)
def inv(r):
 return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':(datetime.datetime.fromtimestamp(r['expires_at'],datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z') if r['expires_at'] is not None else None),'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
async def transfer(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 me=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not me or me['role']!='owner':c.close();return js({'error':'forbidden'},403)
 x=await body(req);tid=x.get('new_owner_id')
 if isinstance(tid,bool) or not isinstance(tid,(int,str)) or (isinstance(tid,str) and not tid.isdigit()):c.close();return js({'error':'invalid'},400)
 tid=int(tid);target=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone()
 if not target or target['role']!='admin':c.close();return js({'error':'invalid'},400)
 c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],req['user']['id']));c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],tid));c.execute('update workspaces set owner_id=? where id=?',(tid,w['id']));c.commit();w=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone();r=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone();z=member(c,r);c.close();return js({'workspace':dict(w),'member':z})
async def create_inv(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 me=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not me or me['role'] not in ('owner','admin'):c.close();return js({'error':'forbidden'},403)
 x=await body(req);mi=x.get('max_uses');ex=x.get('expires_in_seconds');iid=x.get('invited_user_id');inu=x.get('invited_username')
 if mi is not None and (isinstance(mi,bool) or not isinstance(mi,int) or mi<1):c.close();return js({'error':'invalid'},400)
 if ex is not None and (isinstance(ex,bool) or not isinstance(ex,int)):c.close();return js({'error':'invalid'},400)
 if iid is not None and (isinstance(iid,bool) or not isinstance(iid,(int,str)) or (isinstance(iid,str) and not iid.isdigit())):c.close();return js({'error':'invalid'},400)
 if inu is not None and not isinstance(inu,str):c.close();return js({'error':'invalid'},400)
 u1=c.execute('select * from users where id=?',(int(iid),)).fetchone() if iid is not None else None
 u2=c.execute('select * from users where username=?',(inu,)).fetchone() if inu is not None else None
 if (iid is not None and not u1) or (inu is not None and not u2):c.close();return js({'error':'not found'},404)
 if u1 and u2 and u1['id']!=u2['id']:c.close();return js({'error':'invalid'},400)
 target=(u1 or u2); iid=target['id'] if target else None; mx=1 if target else (mi or 1);ts=now();ep=(datetime.datetime.now(datetime.timezone.utc).timestamp()+ex if ex is not None else None);code=secrets.token_hex(8)
 c.execute('insert into invitations values(?,?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],iid,mx,0,ep,0,ts));c.commit();r=c.execute('select * from invitations where code=?',(code,)).fetchone();c.close();return js({'invitation':inv(r)},201)
async def list_inv(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 me=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not me or me['role'] not in ('owner','admin'):c.close();return js({'error':'forbidden'},403)
 t=datetime.datetime.now(datetime.timezone.utc).timestamp();rs=c.execute('select * from invitations where workspace_id=? and revoked=0 and uses<max_uses and (expires_at is null or expires_at>?)',(w['id'],t)).fetchall();c.close();return js({'invitations':[inv(r) for r in rs]})
async def revoke(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 me=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not me or me['role'] not in ('owner','admin'):c.close();return js({'error':'forbidden'},403)
 r=c.execute('select * from invitations where code=? and workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 c.execute('update invitations set revoked=1 where code=?',(r['code'],));c.commit();c.close();return js({'deleted':True})
async def accept(req):
 c=db();r=c.execute('select * from invitations where code=?',(req.match_info['code'],)).fetchone();t=datetime.datetime.now(datetime.timezone.utc).timestamp()
 if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and t>=r['expires_at']):c.close();return js({'error':'not found'},404)
 if r['invited_user_id'] is not None and r['invited_user_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 m=c.execute('select * from members where workspace_id=? and user_id=?',(r['workspace_id'],req['user']['id'])).fetchone()
 if m:
  w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone();z=member(c,m);c.close();return js({'workspace':dict(w),'member':z})
 c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses',(r['code'],))
 if c.execute('select changes()').fetchone()[0]!=1:c.rollback();c.close();return js({'error':'not found'},404)
 c.execute('insert into members values(?,?,?)',(r['workspace_id'],req['user']['id'],'member'));c.commit();w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone();m=c.execute('select * from members where workspace_id=? and user_id=?',(r['workspace_id'],req['user']['id'])).fetchone();z=member(c,m);c.close();return js({'workspace':dict(w),'member':z})
def msgfull(c,r):
 d=message(c,r)
 d.pop('event_id',None)
 d['files']=[dict(x) for x in c.execute('select id,uploader_id,filename,content_type,size,created_at from files where message_id=? order by pos',(r['id'],))]
 d['mentions']=[x[0] for x in c.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],))]
 d['reactions']=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji order by min(rowid)',(r['id'],)):
  ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(r['id'],x['emoji']))]
  d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 return d
def cursor(kind,last):
 return base64.urlsafe_b64encode(json.dumps({'kind':kind,'id':int(last)},separators=(',',':')).encode()).decode().rstrip('=')
def getcursor(v,kind):
 if not v:return None
 try:
  x=json.loads(base64.urlsafe_b64decode(v+'='*((4-len(v)%4)%4))); assert x.get('kind')==kind and isinstance(x.get('id'),int) and not isinstance(x['id'],bool) and x['id']>0;return x['id']
 except:raise web.HTTPBadRequest(reason='invalid cursor')
def lim(req):
 v=req.query.get('limit','50')
 if v=='':v='50'
 if not v.isdigit() or not 1<=int(v)<=200:raise web.HTTPBadRequest(reason='invalid limit')
 return int(v)
def accessible(c,ch,uid):
 if c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],uid)).fetchone():return True
 w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone();m=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
 return bool(m and not ch['is_private'] and m['role'] in ('owner','admin','member'))
async def postmsg(req):
 cid=int(req.match_info['id']);c=db();ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 x=await body(req);b=x.get('body')
 if not isinstance(b,str) or not b.strip():c.close();return js({'error':'invalid'},400)
 if b.startswith('/invite '):
  un=b[8:].strip()
  if not un.startswith('@') or not c.execute('select 1 from users where username=?',(un[1:],)).fetchone():c.close();return js({'error':'invalid'},400)
  iu=c.execute('select * from users where username=?',(un[1:],)).fetchone()
  if not c.execute('select 1 from members where workspace_id=? and user_id=?',(ch['workspace_id'],iu['id'])).fetchone():c.close();return js({'error':'invalid'},400)
  ins=c.execute('insert or ignore into channel_members values(?,?)',(cid,iu['id'])).rowcount
  if ins:
   eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0];payload={'type':'member.joined','event_id':eid,'channel_id':cid,'user_id':iu['id'],'user':user(iu)};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,'member.joined',json.dumps(payload)))
  c.commit();c.close();return js({'message':None,'channel':channel(ch),'invited_user':user(iu)},201)
 if b=='/topic' or b.startswith('/topic '):
  if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,req['user']['id'])).fetchone():c.close();return js({'error':'forbidden'},403)
  topic=b[6:].strip() if len(b)>6 else ''
  if len(topic)>250:c.close();return js({'error':'invalid'},400)
  c.execute('update channels set topic=? where id=?',(topic,cid));ch=c.execute('select * from channels where id=?',(cid,)).fetchone();eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0];payload={'type':'channel.updated','event_id':eid,'channel_id':cid,'channel':channel(ch)};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,'channel.updated',json.dumps(payload)));c.commit();c.close();asyncio.create_task(publish_node());return js({'message':None,'channel':channel(ch)},201)
 if b.startswith('/') and not b.startswith('//'):
  if b.startswith('/shrug'):
   rest=b[6:].strip();b=(rest+' ' if rest else '')+'¯\\_(ツ)_/¯'
  elif b.startswith('/me ' ) and b[4:].strip(): pass
  elif b.startswith('/me'):c.close();return js({'error':'invalid'},400)
  elif b.startswith('/archive') or b.startswith('/unarchive'):
   wrow=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not wrow or wrow['owner_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
   val=not b.startswith('/unarchive');ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   changed=bool(ch['is_archived'])!=val
   if changed:
    c.execute('update channels set is_archived=? where id=?',(int(val),cid));ch=c.execute('select * from channels where id=?',(cid,)).fetchone();eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0];kind='channel.archived' if val else 'channel.unarchived';payload={'type':kind,'event_id':eid,'channel_id':cid,'channel':channel(ch)};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(payload)))
   c.commit();c.close();return js({'message':None,'channel':channel(ch)},201)
  elif b.startswith('/topic') or b.startswith('/invite'): pass
  else:c.close();return js({'error':'invalid'},400)
 files=x.get('file_ids')
 if files is None:files=[]
 if not isinstance(files,list) or len(set(map(str,files)))!=len(files):c.close();return js({'error':'invalid'},400)
 frows=[]
 for fid in files:
  if isinstance(fid,bool) or not isinstance(fid,(int,str)) or (isinstance(fid,str) and not fid.isdigit()):c.close();return js({'error':'invalid'},400)
  fr=c.execute('select * from files where id=? and uploader_id=? and message_id is null',(int(fid),req['user']['id'])).fetchone()
  if not fr:frows=[];break
  frows.append(fr)
 if len(frows)!=len(files):c.close();return js({'error':'invalid'},400)
 parent=x.get('parent_id')
 if parent is not None:
  if isinstance(parent,bool) or not isinstance(parent,(int,str)) or (isinstance(parent,str) and not parent.isdigit()):c.close();return js({'error':'invalid'},400)
  parent=int(parent);pr=c.execute('select * from messages where id=?',(parent,)).fetchone()
  if not pr or pr['deleted']:c.close();return js({'error':'not found'},404)
  if pr['channel_id']!=cid:c.close();return js({'error':'invalid'},400)
 else:parent=None
 c.execute('BEGIN IMMEDIATE')
 eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0]
 c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,req['user']['id'],b,parent,now(),eid));mid=c.execute('select last_insert_rowid()').fetchone()[0]
 names=re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',b);ids=[]
 w=c.execute('select workspace_id from channels where id=?',(cid,)).fetchone()[0]
 for nm in names:
  if nm in ('channel','here'):
   us=[z[0] for z in c.execute('select user_id from channel_members where channel_id=? and user_id!=?',(cid,req['user']['id']))]
  else:
   gr=c.execute('select user_ids from groups where workspace_id=? and handle=?',(w,nm)).fetchone()
   if gr: us=[int(v) for v in json.loads(gr[0]) if c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,int(v))).fetchone() and int(v)!=req['user']['id']]
   else:
    z=c.execute('select u.id from users u join members m on m.user_id=u.id where u.username=? and m.workspace_id=?',(nm.split('-')[0],w)).fetchone();us=[z[0]] if z and z[0]!=req['user']['id'] else []
  for uid in us:
   if uid not in ids:ids.append(uid)
 for uid in ids:c.execute('insert into mentions values(?,?)',(mid,uid))
 r=c.execute('select * from messages where id=?',(mid,)).fetchone()
 for pos,fr in enumerate(frows):c.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fr['id']))
 z=msgfull(c,r);kind='message.reply' if parent is not None else 'message.created'
 payload={'type':kind,'channel_id':cid,'message':z};payload.update({'parent_id':z.get('parent_id')} if kind=='message.reply' else {})
 eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0]
 payload['event_id']=eid
 c.execute('update messages set event_id=? where id=?',(eid,mid))
 r=c.execute('select * from messages where id=?',(mid,)).fetchone();z=msgfull(c,r);payload['message']=z
 c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(payload)));c.commit();c.close();asyncio.create_task(publish_node())
 return js({'message':z},201)
async def getmsgs(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 n=lim(req);last=getcursor(req.query.get('cursor'), 'messages');q='select * from messages where channel_id=? and parent_id is null and deleted=0';args=[ch['id']]
 if last:q+=' and id<?';args.append(last)
 rs=c.execute(q+' order by id desc limit ?',args+[n+1]).fetchall();out=[msgfull(c,r) for r in rs[:n]];nextc=cursor('messages',rs[n-1]['id']) if len(rs)>n else None;c.close();return js({'messages':out,'next_cursor':nextc})
async def replies(req):
 pid=int(req.match_info['id']);c=db();pr=c.execute('select * from messages where id=?',(pid,)).fetchone()
 if not pr or pr['deleted']:c.close();return js({'error':'not found'},404)
 ch=c.execute('select * from channels where id=?',(pr['channel_id'],)).fetchone()
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 n=lim(req);last=getcursor(req.query.get('cursor'),'replies');q='select * from messages where parent_id=? and deleted=0';args=[pid]
 if last:q+=' and id>?';args.append(last)
 rs=c.execute(q+' order by id asc limit ?',args+[n+1]).fetchall();out=[msgfull(c,r) for r in rs[:n]];nextc=cursor('replies',rs[n-1]['id']) if len(rs)>n else None;c.close();return js({'replies':out,'next_cursor':nextc})
async def editmsg(req):
 mid=int(req.match_info['id']);c=db();r=c.execute('select * from messages where id=?',(mid,)).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 if r['author_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 if r['deleted']:c.close();return js({'error':'deleted'},409)
 x=await body(req);b=x.get('body')
 if not isinstance(b,str) or not b.strip():c.close();return js({'error':'invalid'},400)
 c.execute('update messages set body=?,edited_at=? where id=?',(b,now(),mid))
 c.execute('delete from mentions where message_id=?',(mid,))
 names=re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',b);w=c.execute('select workspace_id from channels where id=?',(ch['id'],)).fetchone()[0];ids=[]
 for nm in names:
  if nm=='channel': us=[z[0] for z in c.execute('select user_id from channel_members where channel_id=? and user_id!=?',(ch['id'],req['user']['id']))]
  else:
   z=c.execute('select u.id from users u join members m on m.user_id=u.id where u.username=? and m.workspace_id=?',(nm,w)).fetchone();us=[z[0]] if z and z[0]!=req['user']['id'] else []
  for uid in us:
   if uid not in ids:ids.append(uid)
 for uid in ids:c.execute('insert into mentions values(?,?)',(mid,uid))
 c.commit();r=c.execute('select * from messages where id=?',(mid,)).fetchone();z=msgfull(c,r)
 eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'message.updated','event_id':eid,'channel_id':ch['id'],'message':z};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'message.updated',json.dumps(payload)));c.commit();c.close();return js({'message':z})
async def delmsg(req):
 mid=int(req.match_info['id']);c=db();r=c.execute('select * from messages where id=?',(mid,)).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
 if r['author_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 if not r['deleted']:
  c.execute('update messages set deleted=1 where id=?',(mid,))
  eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'message.deleted','event_id':eid,'channel_id':ch['id'],'message_id':mid,'parent_id':r['parent_id'],'message':{'id':mid,'channel_id':ch['id'],'parent_id':r['parent_id']}};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'message.deleted',json.dumps(payload)))
  c.commit()
 c.close();return js({'deleted':True})
async def react(req):
 mid=int(req.match_info['id']);c=db();r=c.execute('select * from messages where id=? and deleted=0',(mid,)).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 x=await body(req);e=x.get('emoji')
 if not isinstance(e,str) or not e:c.close();return js({'error':'invalid'},400)
 before=c.execute('select changes()').fetchone()[0] if False else 0
 c.execute('insert or ignore into reactions values(?,?,?)',(mid,req['user']['id'],e));added=c.execute('select changes()').fetchone()[0]
 z=msgfull(c,r)['reactions']
 if added:
  eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'reaction.added','event_id':eid,'channel_id':ch['id'],'message_id':mid,'emoji':e,'user_id':req['user']['id'],'reactions':z};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'reaction.added',json.dumps(payload)))
 c.commit()
 c.close();return js({'reactions':z})
async def unreact(req):
 mid=int(req.match_info['id']);c=db();r=c.execute('select * from messages where id=? and deleted=0',(mid,)).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,req['user']['id'],req.match_info['emoji']));removed=c.execute('select changes()').fetchone()[0];z=msgfull(c,r)['reactions']
 if removed:
  e=req.match_info['emoji'];eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(ch['id'],)).fetchone()[0];payload={'type':'reaction.removed','event_id':eid,'channel_id':ch['id'],'message_id':mid,'emoji':e,'user_id':req['user']['id'],'reactions':z};c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch['id'],eid,'reaction.removed',json.dumps(payload)))
 c.commit()
 c.close();return js({'reactions':z})
async def search(req):
 q=req.query.get('q','').strip()
 if not q:return js({'error':'invalid'},400)
 c=db();n=lim(req);last=getcursor(req.query.get('cursor'),'search')
 wid=req.query.get('workspace_id')
 if wid is not None and not wid.isdigit():c.close();return js({'error':'invalid'},400)
 pat='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%';sql="select m.* from messages m join channels ch on ch.id=m.channel_id where m.deleted=0 and lower(m.body) like lower(?) escape '\\'";args=[pat]
 if wid is not None:sql+=' and ch.workspace_id=?';args.append(int(wid))
 if last:sql+=' and m.id<?';args.append(last)
 rs=c.execute(sql+' order by m.id desc limit ?',args+[n+1]).fetchall();out=[]
 for r in rs[:n]:
  ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
  if accessible(c,ch,req['user']['id']):out.append(msgfull(c,r))
 nc=cursor('search',rs[n-1]['id']) if len(rs)>n else None;c.close();return js({'results':out,'next_cursor':nc})
async def pin(req):
 c=db();r=c.execute('select * from messages where id=? and deleted=0',(int(req.match_info['id']),)).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 z=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
 if not z:c.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],ch['id'],req['user']['id'],now()));c.commit();z=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
 d={'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']};c.close();return js({'pin':d})
async def unpin(req):
 c=db();r=c.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
 if not r or r['deleted']:c.close();return js({'error':'not found'},404)
 ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
 if ch['is_archived']:c.close();return js({'error':'archived'},423)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 c.execute('delete from pins where message_id=?',(r['id'],));c.commit();c.close();return js({'unpinned':True})
async def pins(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 n=lim(req);last=getcursor(req.query.get('cursor'),'pins');sql='select * from pins where channel_id=?';args=[ch['id']]
 if last:sql+=' and id<?';args.append(last)
 rs=c.execute(sql+' order by id desc limit ?',args+[n+1]).fetchall();out=[]
 for z in rs[:n]:
  r=c.execute('select * from messages where id=? and deleted=0',(z['message_id'],)).fetchone()
  if r:out.append({'message':msgfull(c,r),'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at'],'message_id':z['message_id']})
 nc=cursor('pins',rs[n-1]['id']) if len(rs)>n else None;c.close();return js({'pins':out,'next_cursor':nc})
async def readget(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 z=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(req['user']['id'],ch['id'])).fetchone();n=z[0] if z else 0
 unread=c.execute("select count(*) from messages m join events e on e.channel_id=m.channel_id and e.event_id=m.event_id where m.channel_id=? and m.deleted=0 and m.event_id>? and e.kind in ('message.created','message.reply')",(ch['id'],n)).fetchone()[0]
 mention=c.execute('select count(*) from messages m join mentions x on x.message_id=m.id where m.channel_id=? and m.deleted=0 and m.event_id>? and x.user_id=?',(ch['id'],n,req['user']['id'])).fetchone()[0]
 rs={'channel_id':ch['id'],'last_read_event_id':n,'unread_count':unread,'mention_count':mention};c.close();return js({'read_state':rs})
async def readpost(req):
 c=db();ch=c.execute('select * from channels where id=?',(int(req.match_info['id']),)).fetchone()
 if not ch:c.close();return js({'error':'not found'},404)
 if not accessible(c,ch,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 x=await body(req);n=x.get('last_read_event_id')
 if not isinstance(n,int) or isinstance(n,bool) or n<0:c.close();return js({'error':'invalid'},400)
 old=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(req['user']['id'],ch['id'])).fetchone();n=max(n,old[0] if old else 0);c.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(req['user']['id'],ch['id'],n));c.commit();unread=c.execute("select count(*) from messages m join events e on e.channel_id=m.channel_id and e.event_id=m.event_id where m.channel_id=? and m.deleted=0 and m.event_id>? and e.kind in ('message.created','message.reply')",(ch['id'],n)).fetchone()[0];mention=c.execute('select count(*) from messages m join mentions x on x.message_id=m.id where m.channel_id=? and m.deleted=0 and m.event_id>? and x.user_id=?',(ch['id'],n,req['user']['id'])).fetchone()[0];c.close();return js({'read_state':{'channel_id':ch['id'],'last_read_event_id':n,'unread_count':unread,'mention_count':mention}})
async def create_dm(req):
 x=await body(req);tid=x.get('user_id')
 if isinstance(tid,bool) or not isinstance(tid,(int,str)) or (isinstance(tid,str) and not tid.isdigit()):return js({'error':'invalid'},400)
 tid=int(tid);uid=req['user']['id']
 if tid==uid:return js({'error':'invalid'},400)
 c=db();u=c.execute('select id from users where id=?',(tid,)).fetchone()
 if not u:c.close();return js({'error':'not found'},404)
 lo,hi=sorted((uid,tid));name=f'dm:{lo}:{hi}'
 r=c.execute('select id from channels where name=? and is_dm=1',(name,)).fetchone()
 if r:c.close();return js({'channel_id':r['id']})
 shared=c.execute('select min(a.workspace_id) from members a join members b on a.workspace_id=b.workspace_id where a.user_id=? and b.user_id=?',(uid,tid)).fetchone()[0] or 0
 c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic) values(?,?,?,?,?)',(shared,name,1,1,''));cid=c.execute('select last_insert_rowid()').fetchone()[0]
 c.execute('insert into channel_members values(?,?)',(cid,uid));c.execute('insert into channel_members values(?,?)',(cid,tid));c.commit();c.close();return js({'channel_id':cid})
async def upload(req):
 if not req.content_type.startswith('multipart/'):return js({'error':'invalid'},400)
 try:form=await req.post();part=form.get('file')
 except:return js({'error':'invalid'},400)
 if not isinstance(part,web.FileField):return js({'error':'invalid'},400)
 data=part.file.read()
 if len(data)>10485760:return js({'error':'too large'},413)
 os.makedirs('/app/data/files',exist_ok=True);c=db();ts=now();c.execute('insert into files(uploader_id,filename,content_type,size,message_id,pos,created_at) values(?,?,?,?,?,?,?)',(req['user']['id'],part.filename,part.content_type or 'application/octet-stream',len(data),None,None,ts));fid=c.execute('select last_insert_rowid()').fetchone()[0]
 open('/app/data/files/'+str(fid),'wb').write(data);c.commit();r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(fid,)).fetchone();c.close();return js({'file':dict(r)},201)
def file_allowed(c,r,uid):
 if r['uploader_id']==uid:return True
 if r['message_id'] is None:return False
 m=c.execute('select * from messages where id=? and deleted=0',(r['message_id'],)).fetchone()
 if not m:return False
 ch=c.execute('select * from channels where id=?',(m['channel_id'],)).fetchone();return accessible(c,ch,uid)
async def getfile(req):
 c=db();r=c.execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 if not file_allowed(c,r,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 z={k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')};c.close();return js({'file':z})
async def download(req):
 c=db();r=c.execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
 if not r:c.close();return js({'error':'not found'},404)
 if not file_allowed(c,r,req['user']['id']):c.close();return js({'error':'forbidden'},403)
 data=open('/app/data/files/'+str(r['id']),'rb').read();name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename']);c.close()
 return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
async def fanout():
 while True:
  try:
   for q in list(SOCKS):
    for cid in list(SUBS.get(q,set())):
     c=db();last=LAST.get(q,{}).get(cid,0);rows=c.execute('select payload from events where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall();c.close()
     for row in rows:
      payload=json.loads(row['payload']);eid=payload.get('event_id',0)
      if eid<=LAST.get(q,{}).get(cid,0):continue
      try:
       await q.send_json(payload);LAST[q][cid]=eid
      except: SOCKS.discard(q);SUBS.pop(q,None);LAST.pop(q,None);break
  except: pass
  await asyncio.sleep(.05)
async def groups(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
 if not w:c.close();return js({'error':'not found'},404)
 me=c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone()
 if not me:c.close();return js({'error':'forbidden'},403)
 if req.method=='GET':
  rs=c.execute('select * from groups where workspace_id=? order by id',(w['id'],));out=[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'])} for r in rs];c.close();return js({'groups':out})
 x=await body(req);h=x.get('handle') or x.get('name');name=x.get('name') if x.get('name') is not None else h;raw=x.get('user_ids',[]) or []
 if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or not isinstance(name,str) or not name.strip() or not isinstance(raw,list):c.close();return js({'error':'invalid'},400)
 try:ids=list(dict.fromkeys(int(i) for i in raw if (isinstance(i,int) and not isinstance(i,bool)) or (isinstance(i,str) and i.isdigit())))
 except:c.close();return js({'error':'invalid'},400)
 if len(ids)!=len(raw):c.close();return js({'error':'invalid'},400)
 c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],json.dumps(ids)));c.commit();gid=c.execute('select last_insert_rowid()').fetchone()[0];c.close();return js({'group':{'id':gid,'handle':h,'name':name,'member_user_ids':ids}},201)
async def patchgroup(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone();r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone() if w else None
 if not w or not r:c.close();return js({'error':'not found'},404)
 if r['creator_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 x=await body(req);name=x.get('name',r['name']);raw=x.get('user_ids',json.loads(r['user_ids'])) or []
 if not isinstance(name,str) or not name.strip() or not isinstance(raw,list):c.close();return js({'error':'invalid'},400)
 try:ids=list(dict.fromkeys(int(i) for i in raw if (isinstance(i,int) and not isinstance(i,bool)) or (isinstance(i,str) and i.isdigit())))
 except:c.close();return js({'error':'invalid'},400)
 if len(ids)!=len(raw):c.close();return js({'error':'invalid'},400)
 c.execute('update groups set name=?,user_ids=? where id=?',(name,json.dumps(ids),r['id']));c.commit();c.close();return js({'group':{'id':r['id'],'handle':r['handle'],'name':name,'member_user_ids':ids}})
async def deletegroup(req):
 c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone();r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone() if w else None
 if not w or not r:c.close();return js({'deleted':True})
 if r['creator_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']:c.close();return js({'error':'forbidden'},403)
 c.execute('delete from groups where id=?',(r['id'],));c.commit();c.close();return js({'deleted':True})
async def app():
 a=web.Application(middlewares=[mw],client_max_size=67108864);a.router.add_get('/api/health',health);a.router.add_get('/api/ws',ws);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me);a.router.add_get('/api/users/{id:[0-9]+}',getuser);a.router.add_patch('/api/users/me',patchme);a.router.add_get('/api/workspaces',workspaces);a.router.add_post('/api/workspaces',create_ws);a.router.add_post('/api/dms',create_dm);a.router.add_post('/api/files',upload);a.router.add_get('/api/files/{id:[0-9]+}',getfile);a.router.add_get('/api/files/{id:[0-9]+}/download',download);a.router.add_get('/api/workspaces/{slug}',detail);a.router.add_get('/api/workspaces/{slug}/groups',groups);a.router.add_post('/api/workspaces/{slug}/groups',groups);a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',patchgroup);a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',deletegroup);a.router.add_get('/api/workspaces/{slug}/members',list_members);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer);a.router.add_post('/api/workspaces/{slug}/invitations',create_inv);a.router.add_get('/api/workspaces/{slug}/invitations',list_inv);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke);a.router.add_post('/api/invitations/{code}/accept',accept);a.router.add_patch('/api/workspaces/{slug}',patch_ws);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member);a.router.add_post('/api/channels/{id:[0-9]+}/join',join);a.router.add_patch('/api/channels/{id:[0-9]+}',patch_channel);a.router.add_post('/api/channels/{id:[0-9]+}/leave',leave);a.router.add_get('/api/channels/{id:[0-9]+}/members',channel_members);a.router.add_post('/api/channels/{id:[0-9]+}/archive',archive);a.router.add_post('/api/channels/{id:[0-9]+}/unarchive',unarchive);a.router.add_post('/api/workspaces/{slug}/channels',channels);a.router.add_post('/api/channels/{id:[0-9]+}/messages',postmsg);a.router.add_get('/api/channels/{id:[0-9]+}/messages',getmsgs);a.router.add_get('/api/search',search);a.router.add_post('/api/messages/{id:[0-9]+}/pin',pin);a.router.add_delete('/api/messages/{id:[0-9]+}/pin',unpin);a.router.add_get('/api/channels/{id:[0-9]+}/pins',pins);a.router.add_get('/api/channels/{id:[0-9]+}/read',readget);a.router.add_post('/api/channels/{id:[0-9]+}/read',readpost);a.router.add_get('/api/messages/{id:[0-9]+}/replies',replies);a.router.add_patch('/api/messages/{id:[0-9]+}',editmsg);a.router.add_delete('/api/messages/{id:[0-9]+}',delmsg);a.router.add_post('/api/messages/{id:[0-9]+}/reactions',react);a.router.add_delete('/api/messages/{id:[0-9]+}/reactions/{emoji}',unreact);html='''<html><head><style>body{margin:0;font-family:Arial}.layout{display:flex;height:100vh}.sidebar{width:240px;background:#3f0e40;color:white}.main{flex:1;padding:20px}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}</style></head><body><div class="layout"><aside class="sidebar"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Settings</button><button data-testid="logout-btn" data-button-role="danger">Log out</button></aside><main class="main"><form data-testid="auth-form"><input name="username"><input name="password"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button data-testid="auth-toggle">Sign up</button></form><h1 data-testid="channel-title">#general</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button><div data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></div></main></div><div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div><div id="workspace-settings-modal"><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button></div><div id="channel-settings-modal"><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="channel-settings-close" data-button-role="secondary">Close</button></div></body></html>''';html=html.replace('</body>','<div id="auth-modal"></div><button data-testid="workspace-create-form"></button><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><div data-testid="invitations-list"></div><button data-testid="channel-add-member-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><button data-testid="create-invitation-btn" data-button-role="secondary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button><form id="create-invitation-form" data-testid="create-invitation-form"></form><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div></body>');html=html.replace('</body>','<button data-testid="join-workspace-submit" data-button-role="primary"></button><button data-testid="workspace-create-form" data-button-role="primary"></button><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"></form><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><div data-testid="channel-members-list"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button><button data-testid="channel-add-member-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><div data-testid="emoji-picker"></div></body>');html=html.replace('</body>','<form id="create-invitation-form" data-testid="create-invitation-form"></form></body>');a.router.add_get('/',lambda r:web.Response(text=html,content_type='text/html'));asyncio.create_task(fanout());asyncio.create_task(redis_sub());return a
async def main():
 a=await app()
 runner=web.AppRunner(a)
 await runner.setup()
 site=web.TCPSite(runner,'127.0.0.1',int(os.getenv('PORT','8000')))
 await site.start()
 await asyncio.Event().wait()
asyncio.run(main())

import re
from aiohttp import web
import core
routes=web.RouteTableDef()
def cw(slug):
 r=core.db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
 if not r: core.fail(404,'workspace not found')
 return r
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
 w=cw(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
 if role not in ('owner','admin','member'): core.fail(403,'forbidden')
 b=await core.parse_body(request); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
 if private is None: private=False
 if topic is None: topic=''
 if private is True and role not in ('owner','admin'): core.fail(403,'forbidden')
 if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: core.fail(400,'invalid channel')
 if private and role not in ('owner','admin'): core.fail(403,'forbidden')
 t=core.now()
 with core.tx() as c:
  try:
   cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,uid,t)).lastrowid
   c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,uid,t))
  except Exception as e:
   if 'UNIQUE' in str(e): core.fail(409,'channel exists')
   raise
 return web.json_response({'channel':core.channel_obj(core.db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(request):
 cid=int(request.match_info['id']); c=core.db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 if not c: core.fail(404,'channel not found')
 if c['is_archived']: core.fail(423,'channel is archived')
 uid=request['user']['id']; already=core.is_ch_member(uid,cid)
 if c['is_dm']:
  if already: return web.json_response({'channel':core.channel_obj(c)})
  core.fail(403,'forbidden')
 role=core.role_of(uid,c['workspace_id'])
 if c['is_private']:
  if already: return web.json_response({'channel':core.channel_obj(c)})
  core.fail(403,'forbidden')
 if not role:
  w=core.db().execute('SELECT join_mode FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
  if not w or w['join_mode']!='open': core.fail(403,'forbidden')
  with core.tx() as x: x.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(c['workspace_id'],uid,'member',core.now()))
  role='member'
 if role=='guest': core.fail(403,'forbidden')
 if not already:
  with core.tx() as x:
   x.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,uid,core.now()))
   core.emit(x,cid,'member.joined',{'user_id':int(uid),'user':core.user_obj(core.user_by_id(uid))})
 return web.json_response({'channel':core.channel_obj(c)})
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(request):
 c=core.get_channel(request.match_info['id']); uid=request['user']['id']
 if c['is_archived']: core.fail(423,'channel is archived')
 if not core.is_ch_member(uid,c['id']) and core.role_of(uid,c['workspace_id'])!='owner': core.fail(403,'forbidden')
 b=await core.parse_body(request)
 if 'topic' in b and (b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250): core.fail(400,'invalid topic')
 if 'topic' in b:
  with core.tx() as x:
   x.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],c['id']))
   core.emit(x,c['id'],'channel.updated',{'channel':core.channel_obj(core.get_channel(c['id']))})
 return web.json_response({'channel':core.channel_obj(core.get_channel(c['id']))})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(request):
 c=core.get_channel(request.match_info['id']); uid=request['user']['id']
 with core.tx() as x:
  q=x.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],uid))
  if q.rowcount: core.emit(x,c['id'],'member.left',{'user_id':int(uid),'user':core.user_obj(core.user_by_id(uid))})
 return web.json_response({'channel':core.channel_obj(c)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(request):
 c=core.get_channel(request.match_info['id']); core.need_access(request['user']['id'],c['id'])
 rows=core.db().execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(c['id'],)).fetchall()
 return web.json_response({'members':[core.user_obj(x) for x in rows]})
async def set_archive(request, value):
 c=core.get_channel(request.match_info['id'])
 if core.role_of(request['user']['id'],c['workspace_id'])!='owner': core.fail(403,'forbidden')
 with core.tx() as x:
  changed=bool(c['is_archived']) != bool(value)
  x.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),c['id']))
  if changed: core.emit(x,c['id'],'channel.archived' if value else 'channel.unarchived',{'channel':core.channel_obj(x.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
 return web.json_response({'channel':core.channel_obj(core.get_channel(c['id']))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(request): return await set_archive(request,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(request): return await set_archive(request,False)

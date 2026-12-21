import os,secrets,hashlib
from aiohttp import web
import core
routes=web.RouteTableDef()
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
 return web.json_response({'user':core.user_by_id(int(request.match_info['id'])) and core.user_obj(core.user_by_id(int(request.match_info['id'])))})
@routes.patch('/api/users/me')
async def patch_user(request):
 b=await core.parse_body(request)
 allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
 vals={k:b[k] for k in allowed if k in b}
 limits={'display_name':80,'timezone':64,'avatar_url':500,'status_text':100,'status_emoji':64}
 for k,v in vals.items():
  if not isinstance(v,str) or len(v)>limits[k]: core.fail(400,'invalid profile')
 if 'display_name' in vals and (not vals['display_name'].strip() or len(vals['display_name'])<1): core.fail(400,'invalid profile')
 if 'timezone' in vals:
  if not vals['timezone']:
   core.fail(400,'invalid timezone')
  try:
   from zoneinfo import ZoneInfo
   ZoneInfo(vals['timezone'])
  except Exception: core.fail(400,'invalid timezone')
 with core.tx() as c:
  for k,v in vals.items(): c.execute('UPDATE users SET '+k+'=? WHERE id=?',(v,request['user']['id']))
  user=core.user_obj(c.execute('SELECT * FROM users WHERE id=?',(request['user']['id'],)).fetchone())
  core.emit_global(c,{'type':'user.updated','user':user})
 return web.json_response({'user':user})
@routes.post('/api/dms')
async def dm(request):
 b=await core.parse_body(request); other=core.as_id(b.get('user_id'))
 if other is None: core.fail(400,'invalid user')
 uid=request['user']['id']
 if other==uid: core.fail(400,'cannot DM self')
 core.user_by_id(other)
 low,high=sorted((uid,other)); name=f'dm:{low}:{high}'
 old=core.db().execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
 if old: return web.json_response({'channel_id':int(old['id'])})
 shared=core.db().execute('SELECT MIN(w.id) id FROM workspaces w JOIN members a ON a.workspace_id=w.id AND a.user_id=? JOIN members b ON b.workspace_id=w.id AND b.user_id=?',(uid,other)).fetchone()
 wid=int(shared['id']) if shared and shared['id'] is not None else 0
 with core.tx() as x:
  old=x.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
  if old: cid=int(old['id'])
  else:
   cid=x.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,uid,core.now())).lastrowid
   x.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,uid,core.now()))
   x.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,other,core.now()))
 return web.json_response({'channel_id':int(cid)})
@routes.post('/api/files')
async def upload(request):
 if not request.content_type.startswith('multipart/form-data'): core.fail(400,'multipart required')
 try: form=await request.post()
 except Exception: core.fail(400,'invalid multipart')
 part=form.get('file')
 if not isinstance(part,web.FileField): core.fail(400,'file required')
 data=part.file.read()
 if len(data)>10485760: core.fail(413,'file too large')
 ctype=part.content_type or 'application/octet-stream'; name=part.filename or ''
 with core.tx() as x:
  fid=x.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(request['user']['id'],name,ctype,len(data),core.now())).lastrowid
  os.makedirs('/app/data/files',exist_ok=True)
  open('/app/data/files/'+str(fid),'wb').write(data)
 row=core.db().execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
 return web.json_response({'file':core.file_obj(row)},status=201)
def file_row(fid):
 r=core.db().execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
 if not r: core.fail(404,'file not found')
 return r
def file_allowed(request,r):
 if r['uploader_id']==request['user']['id']: return
 if r['message_id'] is not None:
  m=core.db().execute('SELECT channel_id FROM messages WHERE id=?',(r['message_id'],)).fetchone()
  if m and core.can_access(request['user']['id'],m['channel_id']): return
 core.fail(403,'forbidden')
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
 r=file_row(int(request.match_info['id'])); file_allowed(request,r)
 return web.json_response({'file':core.file_obj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download(request):
 r=file_row(int(request.match_info['id'])); file_allowed(request,r)
 name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
 return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
import re
def group_obj(r):
 ids=[int(x['user_id']) for x in core.db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]
 return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':ids}
def group_ws(slug):
 w=core.get_ws(slug)
 if not core.role_of(request_user,w['id']): core.fail(403,'forbidden')
 return w
def group_request(w,request):
 if not core.role_of(request['user']['id'],w['id']): core.fail(403,'forbidden')
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
 w=core.get_ws(request.match_info['slug']); group_request(w,request)
 return web.json_response({'groups':[group_obj(x) for x in core.db().execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],))]})
def validate_group(b,w):
 h=b.get('handle')
 if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): core.fail(400,'invalid handle')
 n=b.get('name',h)
 if n is None: n=h
 if not isinstance(n,str) or not n.strip() or len(n)>80: core.fail(400,'invalid name')
 ids=b.get('user_ids',[])
 if ids is None: ids=[]
 if not isinstance(ids,list): core.fail(400,'invalid users')
 out=[]
 for v in ids:
  i=core.as_id(v)
  if i is None or i in out: core.fail(400,'invalid users')
  if not core.db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone(): core.fail(400,'invalid users')
  out.append(i)
 return h,n,out
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
 w=core.get_ws(request.match_info['slug']); group_request(w,request); b=await core.parse_body(request); h,n,ids=validate_group(b,w)
 t=core.now()
 with core.tx() as x:
  try: gid=x.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,n,request['user']['id'],t)).lastrowid
  except Exception as e:
   if 'UNIQUE' in str(e): core.fail(409,'group exists')
   raise
  for i in ids: x.execute('INSERT INTO group_members VALUES(?,?)',(gid,i))
 return web.json_response({'group':group_obj(core.db().execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone())},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
 w=core.get_ws(request.match_info['slug']); h=request.match_info['handle']; r=core.db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone()
 if not r: core.fail(404,'group not found')
 if r['created_by']!=request['user']['id'] and core.role_of(request['user']['id'],w['id'])!='owner': core.fail(403,'forbidden')
 b=await core.parse_body(request); n=r['name']; ids=None
 if 'name' in b:
  n=b['name']
  if not isinstance(n,str) or not n.strip() or len(n)>80: core.fail(400,'invalid name')
 if 'user_ids' in b:
  ids=b['user_ids'] or []
  if not isinstance(ids,list): core.fail(400,'invalid users')
  ids=[core.as_id(i) for i in ids]
  if any(i is None or not core.db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone() for i in ids): core.fail(400,'invalid users')
 with core.tx() as x:
  x.execute('UPDATE groups SET name=? WHERE id=?',(n,r['id']))
  if ids is not None:
   x.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
   for i in ids: x.execute('INSERT INTO group_members VALUES(?,?)',(r['id'],i))
 return web.json_response({'group':group_obj(core.db().execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
 w=core.get_ws(request.match_info['slug']); r=core.db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
 if r and r['created_by']!=request['user']['id'] and core.role_of(request['user']['id'],w['id'])!='owner': core.fail(403,'forbidden')
 if r:
  with core.tx() as x: x.execute('DELETE FROM groups WHERE id=?',(r['id'],))
 return web.json_response({'deleted':True})

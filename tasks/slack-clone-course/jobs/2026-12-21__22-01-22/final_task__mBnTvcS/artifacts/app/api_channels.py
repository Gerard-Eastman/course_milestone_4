import re
from aiohttp import web
from core import db,tx,parse_body,now,channel_obj,role_of,ApiError,can_access,can_reach,emit,user_obj
routes=web.RouteTableDef()
def ws(c,s):
 r=c.execute('SELECT * FROM workspaces WHERE slug=?',(s,)).fetchone()
 if not r: raise ApiError(404,'workspace not found')
 return r
def ch(c,i):
 r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
 if not r: raise ApiError(404,'channel not found')
 return r
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
 b=await parse_body(request); c=db(); w=ws(c,request.match_info['slug']); role=role_of(c,request['user']['id'],w['id'])
 if role not in ('owner','admin','member') or (bool(b.get('is_private',False)) and role not in ('owner','admin')): raise ApiError(403,'forbidden')
 name=b.get('name'); topic=b.get('topic','') if b.get('topic') is not None else ''; private=b.get('is_private',False) if b.get('is_private') is not None else False
 if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): raise ApiError(400,'invalid name')
 if not isinstance(topic,str) or len(topic)>250 or not isinstance(private,bool): raise ApiError(400,'invalid channel')
 t=now()
 try:
  with tx(c):
   cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,request['user']['id'],t)); cid=cur.lastrowid
   c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,request['user']['id'],t))
  r=ch(c,cid); c.close(); return web.json_response({'channel':channel_obj(r)},status=201)
 except Exception as e:
  c.close()
  if 'UNIQUE' in str(e): raise ApiError(409,'channel exists')
  raise

@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(request):
 c=db(); r=ch(c,int(request.match_info['id']))
 if r['is_archived']: raise ApiError(423,'channel archived')
 uid=request['user']['id']; role=role_of(c,uid,r['workspace_id']); w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
 if r['is_private']:
  if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],uid)).fetchone():
   c.close(); return web.json_response({'channel':channel_obj(r)})
  raise ApiError(403,'private channel')
 if not role:
  if w['join_mode']!='open': raise ApiError(403,'forbidden')
  with tx(c): c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
  role='member'
 if role=='guest': raise ApiError(403,'forbidden')
 with tx(c):
  cur=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(r['id'],uid,now()))
  if cur.rowcount:
   u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
   emit(c,r['id'],'member.joined',{'user_id':uid,'user':user_obj(u)})
 r=ch(c,r['id']); c.close(); return web.json_response({'channel':channel_obj(r)})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(request):
    c=db(); r=ch(c,int(request.match_info['id']))
    if r['is_archived']: raise ApiError(423,'channel archived')
    uid=request['user']['id']; role=role_of(c,uid,r['workspace_id'])
    member=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],uid)).fetchone()
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
    if not member and w['owner_id']!=uid: raise ApiError(403,'forbidden')
    b=await parse_body(request)
    if 'topic' in b:
        if not isinstance(b['topic'],str) or len(b['topic'])>250: raise ApiError(400,'invalid topic')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],r['id']))
            r2=ch(c,r['id']); emit(c,r['id'],'channel.updated',{'channel':channel_obj(r2)})
    r=ch(c,r['id']); c.close(); return web.json_response({'channel':channel_obj(r)})

@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(request):
    c=db(); r=ch(c,int(request.match_info['id']))
    if not can_reach(c,r,request['user']['id']): raise ApiError(404,'channel not found')
    with tx(c):
        cur=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],request['user']['id']))
        if cur.rowcount:
            u=c.execute('SELECT * FROM users WHERE id=?',(request['user']['id'],)).fetchone()
            emit(c,r['id'],'member.left',{'user_id':request['user']['id'],'user':user_obj(u)})
    r=ch(c,r['id']); c.close(); return web.json_response({'channel':channel_obj(r)})

@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(request):
    c=db(); r=ch(c,int(request.match_info['id']))
    if not can_access(c,request['user']['id'],r): raise ApiError(403,'forbidden')
    rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(r['id'],)).fetchall()
    out=[{'id':int(x['id']),'username':x['username'],'display_name':x['display_name'],'timezone':x['timezone'],'avatar_url':x['avatar_url'],'status_text':x['status_text'],'status_emoji':x['status_emoji']} for x in rows]
    c.close(); return web.json_response({'members':out})

async def _archive(request, value):
    c=db(); r=ch(c,int(request.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
    if w['owner_id']!=request['user']['id']: raise ApiError(403,'forbidden')
    changed=bool(r['is_archived']) != bool(value)
    with tx(c):
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),r['id']))
        if changed:
            r2=ch(c,r['id'])
            emit(c,r['id'],'channel.archived' if value else 'channel.unarchived',{'channel':channel_obj(r2)})
    r=ch(c,r['id']); c.close(); return web.json_response({'channel':channel_obj(r)})

@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(request): return await _archive(request,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(request): return await _archive(request,False)

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(request):
    c=db(); r=ch(c,int(request.match_info['id']))
    if not can_access(c,request['user']['id'],r): raise ApiError(403,'forbidden')
    from core import read_state
    out=read_state(c,request['user']['id'],r['id']); c.close(); return web.json_response({'read_state':out})

@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(request):
    c=db(); r=ch(c,int(request.match_info['id']))
    if not can_access(c,request['user']['id'],r): raise ApiError(403,'forbidden')
    b=await parse_body(request); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: raise ApiError(400,'invalid read state')
    old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(request['user']['id'],r['id'])).fetchone()
    if not old or n>old['last_read_event_id']:
        with tx(c):
            c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(request['user']['id'],r['id'],n))
    from core import read_state
    out=read_state(c,request['user']['id'],r['id']); c.close(); return web.json_response({'read_state':out})

import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,channel_obj,role_of,emit,user_obj
routes=web.RouteTableDef()
def get(c,i):
 r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
 if not r: fail(404,'channel not found')
 return r
def access(c,ch,u):
 r=role_of(c,ch['workspace_id'],u)
 if not r: fail(403,'forbidden')
 if ch['is_private'] and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone(): fail(403,'forbidden')
 return r
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
 b=await parse_body(request); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
 if private is None: private=False
 if topic is None: topic=''
 c=db()
 try:
  w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
  if not w: fail(404,'workspace not found')
  role=role_of(c,w['id'],request['user']['id'])
  if not role: fail(403,'forbidden')
  if role=='guest' or (private is True and role not in ('owner','admin')): fail(403,'forbidden')
  if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
  try:
   with tx(c):
    cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,request['user']['id'],now())).lastrowid
    c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,request['user']['id'],now()))
  except Exception as e:
   if 'UNIQUE' in str(e): fail(409,'channel exists')
   raise
  return web.json_response({'channel':channel_obj(get(c,cid))},status=201)
 finally:c.close()
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(request):
 c=db()
 try:
  ch=get(c,int(request.match_info['id'])); u=request['user']['id']
  if ch['is_archived']: fail(423,'channel archived')
  if ch['is_dm']:
   if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone(): fail(403,'forbidden')
   return web.json_response({'channel':channel_obj(get(c,ch['id']))})
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); role=role_of(c,w['id'],u)
  if ch['is_private']: 
   if not role or not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone(): fail(403,'forbidden')
  elif role=='guest': fail(403,'forbidden')
  elif not role:
   if w['join_mode']!='open': fail(403,'forbidden')
   with tx(c):
    c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],u,'member',now()))
  if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone():
   with tx(c):
    c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],u,now()))
    ur=user_obj(c.execute('SELECT * FROM users WHERE id=?',(u,)).fetchone())
    emit(c,ch['id'],'member.joined',{'user_id':u,'user':ur})
  return web.json_response({'channel':channel_obj(get(c,ch['id']))})
 finally:c.close()
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(request):
 b=await parse_body(request); c=db()
 try:
  ch=get(c,int(request.match_info['id']))
  if ch['is_archived']: fail(423,'channel archived')
  role=role_of(c,ch['workspace_id'],request['user']['id'])
  ismem=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],request['user']['id'])).fetchone()
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
  if not ismem and (not w or w['owner_id']!=request['user']['id']): fail(403,'forbidden')
  if 'topic' in b:
   if not isinstance(b['topic'],str) or len(b['topic'])>250: fail(400,'invalid topic')
   with tx(c):
    c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
    emit(c,ch['id'],'channel.updated',{'channel':channel_obj(get(c,ch['id']))})
  return web.json_response({'channel':channel_obj(get(c,ch['id']))})
 finally:c.close()
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(request):
 c=db()
 try:
  ch=get(c,int(request.match_info['id']))
  from core import can_reach
  if not can_reach(c,ch,request['user']['id']): fail(404,'channel not found')
  existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],request['user']['id'])).fetchone()
  if existed:
   with tx(c):
    c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],request['user']['id']))
    ur=user_obj(c.execute('SELECT * FROM users WHERE id=?',(request['user']['id'],)).fetchone())
    emit(c,ch['id'],'member.left',{'user_id':request['user']['id'],'user':ur})
  return web.json_response({'channel':channel_obj(ch)})
 finally:c.close()
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(request):
 c=db()
 try:
  ch=get(c,int(request.match_info['id']))
  if ch['is_private'] and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],request['user']['id'])).fetchone(): fail(403,'forbidden')
  if not ch['is_private'] and (not role_of(c,ch['workspace_id'],request['user']['id']) or (role_of(c,ch['workspace_id'],request['user']['id'])=='guest' and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],request['user']['id'])).fetchone())): fail(403,'forbidden')
  rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall()
  return web.json_response({'members':[user_obj(x) for x in rows]})
 finally:c.close()
async def set_archive(request, value):
 c=db()
 try:
  ch=get(c,int(request.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
  if w['owner_id']!=request['user']['id']: fail(403,'forbidden')
  changed=bool(ch['is_archived']) != bool(value)
  if changed:
   with tx(c):
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),ch['id']))
    kind='channel.archived' if value else 'channel.unarchived'
    emit(c,ch['id'],kind,{'channel':channel_obj(get(c,ch['id']))})
  return web.json_response({'channel':channel_obj(get(c,ch['id']))})
 finally:c.close()
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(request): return await set_archive(request,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(request): return await set_archive(request,False)
from core import can_access
def rs(c,u,ch):
    h=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone()['n']
    x=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u,ch)).fetchone()
    last=x['last_read_event_id'] if x else 0
    rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0',(ch,)).fetchall()
    unread=0; mention=0
    for m in rows:
        eid=m['event_id']
        if not eid:
            ev=c.execute("SELECT event_id FROM events WHERE channel_id=? AND payload LIKE ? ORDER BY event_id LIMIT 1",(ch,'%%"id":%s%%' % int(m['id']))).fetchone()
            eid=ev['event_id'] if ev else 0
        if eid>last:
            unread+=1
            if c.execute('SELECT 1 FROM mentions WHERE message_id=? AND user_id=?',(m['id'],u)).fetchone():
                mention+=1
    return {'channel_id':int(ch),'last_read_event_id':int(last),'unread_count':int(unread),'mention_count':int(mention)}
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(request):
 c=db()
 try:
  ch=get(c,int(request.match_info['id'])); can_access(c,request['user']['id'],ch['id'])
  return web.json_response({'read_state':rs(c,request['user']['id'],ch['id'])})
 finally:c.close()
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(request):
 b=await parse_body(request); n=b.get('last_read_event_id')
 if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,'invalid read state')
 c=db()
 try:
  ch=get(c,int(request.match_info['id'])); can_access(c,request['user']['id'],ch['id'])
  old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(request['user']['id'],ch['id'])).fetchone()
  if not old or n>old['last_read_event_id']:
   with tx(c):
    c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(request['user']['id'],ch['id'],n))
  return web.json_response({'read_state':rs(c,request['user']['id'],ch['id'])})
 finally:c.close()

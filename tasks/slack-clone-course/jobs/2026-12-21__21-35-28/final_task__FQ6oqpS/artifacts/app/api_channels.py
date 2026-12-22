import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,channel_obj,role_of,user_obj,is_ch_member,need_access,read_state,emit,user_by_id,can_reach
routes=web.RouteTableDef()
def ws(slug):
 c=db(); r=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); c.close()
 if not r: fail(404,'workspace not found')
 return r
def is_member_channel(uid,cid): return is_ch_member(uid,cid)
def get(cid):
 c=db(); r=c.execute('select * from channels where id=?',(cid,)).fetchone(); c.close()
 if not r: fail(404,'channel not found')
 return r
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
 w=ws(request.match_info['slug']); uid=request['user']['id']; role=role_of(uid,w['id'])
 if role not in ('owner','admin','member'): fail(403,'forbidden')
 b=parse_body(request); name=b.get('name'); priv=b.get('is_private',False); topic=b.get('topic','')
 if priv is None: priv=False
 if topic is None: topic=''
 if role=='member' and priv is True: fail(403,'forbidden')
 if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
 if role=='member' and priv: fail(403,'forbidden')
 with tx() as c:
  if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],name)).fetchone(): fail(409,'channel exists')
  t=now(); c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w['id'],name,int(priv),0,topic,0,uid,t)); cid=c.execute('select last_insert_rowid() id').fetchone()['id']; c.execute('insert into channel_members values(?,?,?)',(cid,uid,t)); r=c.execute('select * from channels where id=?',(cid,)).fetchone()
 return web.json_response({'channel':channel_obj(r)},status=201)
@routes.post('/api/channels/{id}/join')
async def join(request):
 cid=as_id(request.match_info['id']); c=db(); r=c.execute('select * from channels where id=?',(cid,)).fetchone()
 if not r:c.close(); fail(404,'channel not found')
 wrow=c.execute('select join_mode from workspaces where id=?',(r['workspace_id'],)).fetchone(); join_mode=wrow['join_mode'] if wrow else 'open'
 uid=request['user']['id']; role_row=c.execute('select role from members where workspace_id=? and user_id=?',(r['workspace_id'],uid)).fetchone()
 cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone()
 if r['is_archived']: c.close(); fail(423,'channel archived')
 if r['is_private']:
  if cm:
   c.close(); return web.json_response({'channel':channel_obj(r)})
  c.close(); fail(403,'forbidden')
 if not role_row and join_mode=='invite_only':c.close();fail(403,'forbidden')
 if role_row and role_row['role']=='guest':c.close();fail(403,'forbidden')
 with tx() as x:
  t=now()
  if not role_row:x.execute('insert into members values(?,?,?,?)',(r['workspace_id'],uid,'member',t))
  before=x.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone()
  x.execute('insert or ignore into channel_members values(?,?,?)',(cid,uid,t))
  out=x.execute('select * from channels where id=?',(cid,)).fetchone()
  if not before: emit(x,cid,'member.joined',{'user_id':uid,'user':user_obj(x.execute('select * from users where id=?',(uid,)).fetchone())})
 c.close(); return web.json_response({'channel':channel_obj(out)})

@routes.patch('/api/channels/{id}')
async def patch_channel(request):
    cid=as_id(request.match_info['id']); r=get(cid); uid=request['user']['id']
    if r['is_archived']: fail(423,'channel archived')
    wrole=role_of(uid,r['workspace_id'])
    if not is_member_channel(uid,cid) and not (wrole=='owner'): fail(403,'forbidden')
    b=parse_body(request); topic=b.get('topic','__missing__')
    if topic != '__missing__':
        if topic is None or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid topic')
        with tx() as c:
            c.execute('update channels set topic=? where id=?',(topic,cid)); r=c.execute('select * from channels where id=?',(cid,)).fetchone(); emit(c,cid,'channel.updated',{'channel':channel_obj(r)})
    return web.json_response({'channel':channel_obj(r)})

@routes.post('/api/channels/{id}/leave')
async def leave(request):
    cid=as_id(request.match_info['id']); r=get(cid); uid=request['user']['id']
    if not can_reach(r,uid): fail(404,'channel not found')
    with tx() as c:
        was=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone(); c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,uid)); r=c.execute('select * from channels where id=?',(cid,)).fetchone()
        if was: emit(c,cid,'member.left',{'user_id':uid,'user':user_obj(c.execute('select * from users where id=?',(uid,)).fetchone())})
    return web.json_response({'channel':channel_obj(r)})

@routes.get('/api/channels/{id}/members')
async def channel_members(request):
    cid=as_id(request.match_info['id']); r=get(cid); need_access(request['user']['id'],r)
    c=db(); rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=? order by u.id',(cid,)).fetchall(); c.close()
    return web.json_response({'members':[user_obj(x) for x in rows]})

@routes.post('/api/channels/{id}/archive')
async def archive(request):
    cid=as_id(request.match_info['id']); r=get(cid)
    if request['user']['id'] != (db().execute('select owner_id from workspaces where id=?',(r['workspace_id'],)).fetchone()['owner_id']): fail(403,'forbidden')
    with tx() as c:
        changed=not bool(r['is_archived']); c.execute('update channels set is_archived=1 where id=?',(cid,)); r=c.execute('select * from channels where id=?',(cid,)).fetchone()
        if changed: emit(c,cid,'channel.archived',{'channel':channel_obj(r)})
    return web.json_response({'channel':channel_obj(r)})

@routes.post('/api/channels/{id}/unarchive')
async def unarchive(request):
    cid=as_id(request.match_info['id']); r=get(cid); c0=db(); owner=c0.execute('select owner_id from workspaces where id=?',(r['workspace_id'],)).fetchone()['owner_id']; c0.close()
    if request['user']['id'] != owner: fail(403,'forbidden')
    with tx() as c:
        changed=bool(r['is_archived']); c.execute('update channels set is_archived=0 where id=?',(cid,)); r=c.execute('select * from channels where id=?',(cid,)).fetchone()
        if changed: emit(c,cid,'channel.unarchived',{'channel':channel_obj(r)})
    return web.json_response({'channel':channel_obj(r)})

@routes.get('/api/channels/{id}/read')
async def get_read(request):
    cid=as_id(request.match_info['id']); ch=get(cid); need_access(request['user']['id'],ch)
    return web.json_response({'read_state':read_state(request['user']['id'],cid)})
@routes.post('/api/channels/{id}/read')
async def post_read(request):
    cid=as_id(request.match_info['id']); ch=get(cid); need_access(request['user']['id'],ch); b=parse_body(request); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,'invalid read state')
    with tx() as c:
        old=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(request['user']['id'],cid)).fetchone()
        head_id=c.execute('select coalesce(max(event_id),0) h from events where channel_id=?',(cid,)).fetchone()['h']
        if not old: c.execute('insert into read_state values(?,?,?)',(request['user']['id'],cid,n))
        elif n>old['last_read_event_id']: c.execute('update read_state set last_read_event_id=? where user_id=? and channel_id=?',(n,request['user']['id'],cid))
    return web.json_response({'read_state':read_state(request['user']['id'],cid)})

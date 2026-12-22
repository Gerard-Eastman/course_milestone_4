import re
from aiohttp import web
import core
routes=web.RouteTableDef()
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
    w=core.get_ws(request.match_info['slug']); role=core.role_of(request['user']['id'],w['id'])
    if role is None or role=='guest': core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if private is True and role not in ('owner','admin'): core.fail(403,'forbidden')
    if not isinstance(private,bool): core.fail(400,'invalid is_private')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): core.fail(400,'invalid name')
    if topic is None: topic=''
    if not isinstance(topic,str) or len(topic)>250: core.fail(400,'invalid topic')
    if core.CONN.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],name)).fetchone(): core.fail(409,'duplicate channel')
    t=core.now()
    with core.tx():
        x=core.CONN.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,request['user']['id'],t))
        cid=x.lastrowid
        core.CONN.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,request['user']['id'],t))
    return web.json_response({'channel':core.channel_obj(core.get_channel(cid))},status=201)
@routes.post('/api/channels/{id}/join')
async def join(request):
    cid=core.as_id(request.match_info['id']); c=core.get_channel(cid); uid=request['user']['id']
    if c['is_archived']: core.fail(423,'channel archived')
    if c['is_dm']:
        if core.is_ch_member(uid,cid): return web.json_response({'channel':core.channel_obj(c)})
        core.fail(403,'forbidden')
    w=core.CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    role=core.role_of(uid,w['id'])
    if c['is_private']:
        if core.is_ch_member(uid,cid): return web.json_response({'channel':core.channel_obj(c)})
        core.fail(403,'forbidden')
    if not role:
        if w['join_mode']!='open': core.fail(403,'forbidden')
        with core.tx(): core.CONN.execute('insert or ignore into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],uid,'member',core.now()))
        role='member'
    if role=='guest': core.fail(403,'forbidden')
    if not core.is_ch_member(uid,cid):
        with core.tx():
            core.CONN.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,uid,core.now()))
            core.emit(cid,'member.joined',{'user_id':uid,'user':core.user_obj(core.user_by_id(uid))})
    return web.json_response({'channel':core.channel_obj(c)})
@routes.patch('/api/channels/{id}')
async def patch_channel(request):
    cid=core.as_id(request.match_info['id']); c=core.get_channel(cid)
    if c['is_archived']: core.fail(423,'channel archived')
    uid=request['user']['id']; w=core.CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if not core.is_ch_member(uid,cid) and w['owner_id']!=uid: core.fail(403,'forbidden')
    b=core.parse_body(await request.read())
    if 'topic' in b:
        topic=b['topic']
        if topic is None or not isinstance(topic,str) or len(topic)>250: core.fail(400,'invalid topic')
        with core.tx():
            core.CONN.execute('update channels set topic=? where id=?',(topic,cid))
            core.emit(cid,'channel.updated',{'channel':core.channel_obj(core.get_channel(cid))})
    else:
        with core.tx(): core.emit(cid,'channel.updated',{'channel':core.channel_obj(c)})
    return web.json_response({'channel':core.channel_obj(core.get_channel(cid))})
@routes.post('/api/channels/{id}/leave')
async def leave(request):
    cid=core.as_id(request.match_info['id']); c=core.get_channel(cid); uid=request['user']['id']
    if not core.can_reach(c,uid): core.fail(404,'channel not found')
    removed=core.is_ch_member(uid,cid)
    if removed:
        with core.tx():
            core.CONN.execute('delete from channel_members where channel_id=? and user_id=?',(cid,uid))
            core.emit(cid,'member.left',{'user_id':uid,'user':core.user_obj(core.user_by_id(uid))})
    return web.json_response({'channel':core.channel_obj(c)})
@routes.get('/api/channels/{id}/members')
async def channel_members(request):
    c=core.get_channel(core.as_id(request.match_info['id'])); core.need_access(request['user']['id'],c['id'])
    rows=core.CONN.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=? order by u.id',(c['id'],)).fetchall()
    return web.json_response({'members':[core.user_obj(x) for x in rows]})
async def set_archive(request,archived):
    c=core.get_channel(core.as_id(request.match_info['id'])); w=core.CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if request['user']['id']!=w['owner_id']: core.fail(403,'forbidden')
    if bool(c['is_archived']) != bool(archived):
        with core.tx():
            core.CONN.execute('update channels set is_archived=? where id=?',(int(archived),c['id']))
            kind='channel.archived' if archived else 'channel.unarchived'
            core.emit(c['id'],kind,{'channel':core.channel_obj(core.get_channel(c['id']))})
    return web.json_response({'channel':core.channel_obj(core.get_channel(c['id']))})
@routes.post('/api/channels/{id}/archive')
async def archive(request): return await set_archive(request,True)
@routes.post('/api/channels/{id}/unarchive')
async def unarchive(request): return await set_archive(request,False)
@routes.get('/api/channels/{id}/read')
async def get_read(request):
    cid=core.as_id(request.match_info['id']); core.need_access(request['user']['id'],cid)
    return web.json_response({'read_state':core.read_state(request['user']['id'],cid)})
@routes.post('/api/channels/{id}/read')
async def post_read(request):
    cid=core.as_id(request.match_info['id']); core.need_access(request['user']['id'],cid)
    b=core.parse_body(await request.read()); n=b.get('last_read_event_id')
    if not core.is_int(n) or n<0: core.fail(400,'invalid last_read_event_id')
    with core.tx():
        old=core.CONN.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(request['user']['id'],cid)).fetchone()
        if old is None: core.CONN.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?)',(request['user']['id'],cid,n))
        elif n>old['last_read_event_id']: core.CONN.execute('update read_state set last_read_event_id=? where user_id=? and channel_id=?',(n,request['user']['id'],cid))
    return web.json_response({'read_state':core.read_state(request['user']['id'],cid)})

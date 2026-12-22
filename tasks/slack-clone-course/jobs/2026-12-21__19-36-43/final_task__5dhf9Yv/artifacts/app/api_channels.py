from aiohttp import web
from core import *
routes=web.RouteTableDef()

def uid(r): return r['user']['id']
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(request):
    c=get_channel(int(request.match_info['id'])); not_archived(c['id']); u=uid(request)
    w=db.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if not is_ch_member(u,c['id']) and w['owner_id']!=u: raise ApiError(403,'forbidden')
    b=await body(request)
    if 'topic' in b and (b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250): raise ApiError(400,'invalid topic')
    if 'topic' in b:
        with tx():
            db.execute('update channels set topic=? where id=?',(b['topic'],c['id']))
            emit(c['id'],'channel.updated',{'channel':channel_obj(get_channel(c['id']))})
    return web.json_response({'channel':channel_obj(get_channel(c['id']))})

@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(request):
    c=get_channel(int(request.match_info['id'])); u=uid(request)
    with tx():
        removed=db.execute('delete from channel_members where channel_id=? and user_id=?',(c['id'],u)).rowcount
        if removed: emit(c['id'],'member.left',{'user_id':u,'user':user_obj(user_by_id(u))})
    return web.json_response({'channel':channel_obj(c)})

@routes.get('/api/channels/{id:[0-9]+}/members')
async def members(request):
    c=get_channel(int(request.match_info['id'])); need_access(uid(request),c['id'])
    rows=db.execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=? order by u.id',(c['id'],)).fetchall()
    return web.json_response({'members':[user_obj(x) for x in rows]})

async def set_archive(request,val):
    c=get_channel(int(request.match_info['id'])); w=db.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if w['owner_id']!=uid(request): raise ApiError(403,'forbidden')
    with tx():
        changed=int(c['is_archived'])!=int(val)
        db.execute('update channels set is_archived=? where id=?',(int(val),c['id']))
        if changed: emit(c['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(get_channel(c['id']))})
    return web.json_response({'channel':channel_obj(get_channel(c['id']))})

@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(request): return await set_archive(request,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(request): return await set_archive(request,False)

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(request):
    c=get_channel(int(request.match_info['id'])); need_access(uid(request),c['id'])
    return web.json_response({'read_state':read_state(uid(request),c['id'])})

@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(request):
    c=get_channel(int(request.match_info['id'])); need_access(uid(request),c['id']); b=await body(request)
    n=b.get('last_read_event_id')
    if not is_int(n) or n<0: raise ApiError(400,'invalid read state')
    old=db.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid(request),c['id'])).fetchone()
    if not old or n>old['last_read_event_id']:
        with tx():
            db.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id where excluded.last_read_event_id>read_state.last_read_event_id',(uid(request),c['id'],n))
    return web.json_response({'read_state':read_state(uid(request),c['id'])})

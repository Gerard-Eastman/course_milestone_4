import re
from aiohttp import web
import core
routes=web.RouteTableDef()
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
    if role not in ('owner','admin','member'): core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); name=b.get('name'); priv=b.get('is_private',False); topic=b.get('topic','')
    if priv is None: priv=False
    if topic is None: topic=''
    if priv is True and role not in ('owner','admin'): core.fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): core.fail(400,'invalid name')
    if not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: core.fail(400,'invalid channel')
    if priv and role not in ('owner','admin'): core.fail(403,'forbidden')
    try:
        with core.tx() as c:
            t=core.now(); cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(priv),0,topic,0,uid,t)).lastrowid
            c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,uid,t))
    except Exception as e:
        if 'UNIQUE constraint failed' in str(e): core.fail(409,'channel exists')
        raise
    return web.json_response({'channel':core.channel_obj(core.get_channel(cid))},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(request):
    ch=core.not_archived(core.get_channel(int(request.match_info['id'])))
    uid=request['user']['id']; role=core.role_of(uid,ch['workspace_id'])
    member=core.is_ch_member(uid,ch['id'])
    if ch['is_private']:
        if not member: core.fail(403,'forbidden')
        return web.json_response({'channel':core.channel_obj(ch)})
    if not role:
        w=core.db().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if w['join_mode']!='open': core.fail(403,'forbidden')
        with core.tx() as c:
            t=core.now(); c.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',t))
            if not member: c.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],uid,t))
    elif role=='guest':
        core.fail(403,'forbidden')
    elif not member:
        with core.tx() as c: c.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],uid,core.now()))
    return web.json_response({'channel':core.channel_obj(ch)})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(request):
    ch=core.get_channel(int(request.match_info['id'])); core.not_archived(ch)
    uid=request['user']['id']; role=core.role_of(uid,ch['workspace_id'])
    if not core.is_ch_member(uid,ch['id']) and not (role=='owner'): core.fail(403,'forbidden')
    b=core.parse_body(await request.read())
    if 'topic' in b:
        if b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250: core.fail(400,'invalid topic')
        with core.tx() as c:
            c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
            core.emit(c,ch['id'],'channel.updated',{'channel':core.channel_obj(core.get_channel(ch['id']))})
    return web.json_response({'channel':core.channel_obj(core.get_channel(ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(request):
    ch=core.get_channel(int(request.match_info['id'])); uid=request['user']['id']
    with core.tx() as c: c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid))
    return web.json_response({'channel':core.channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(request):
    ch=core.get_channel(int(request.match_info['id'])); core.need_access(request['user']['id'],ch['id'])
    rows=core.db().execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY user_id',(ch['id'],)).fetchall()
    return web.json_response({'members':[core.user_obj(core.user_by_id(x['user_id'])) for x in rows]})
async def _archive(request, value):
    ch=core.get_channel(int(request.match_info['id']))
    if core.role_of(request['user']['id'],ch['workspace_id'])!='owner': core.fail(403,'forbidden')
    with core.tx() as c:
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),ch['id']))
        core.emit(c,ch['id'],'channel.archived' if value else 'channel.unarchived',{'channel':core.channel_obj(core.get_channel(ch['id']))})
    return web.json_response({'channel':core.channel_obj(core.get_channel(ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(request): return await _archive(request,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(request): return await _archive(request,False)
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(request):
    cid=int(request.match_info['id']); core.get_channel(cid); core.need_access(request['user']['id'],cid)
    return web.json_response({'read_state':core.read_state(request['user']['id'],cid)})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(request):
    cid=int(request.match_info['id']); core.get_channel(cid); core.need_access(request['user']['id'],cid)
    b=core.parse_body(await request.read()); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: core.fail(400,'invalid last_read_event_id')
    old=core.db().execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(request['user']['id'],cid)).fetchone()
    if not old or n>old['last_read_event_id']:
        with core.tx() as c: c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(request['user']['id'],cid,n))
    return web.json_response({'read_state':core.read_state(request['user']['id'],cid)})

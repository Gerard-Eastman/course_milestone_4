import re
from aiohttp import web
from core import *
from api_workspaces import get_ws
routes=web.RouteTableDef()
def get_channel(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(uid,cid): return db().execute('SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone() is not None
def not_archived(c): 
    if c['is_archived']: fail(423,'channel archived')
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
    w=get_ws(request.match_info['slug']); role=role_of(request['user']['id'],w['id'])
    if not role or role=='guest': fail(403,'forbidden')
    b=await parse_body(request); name=b.get('name'); priv=b.get('is_private',False); topic=b.get('topic','')
    if priv is None: priv=False
    if topic is None: topic=''
    if role=='member' and priv is True: fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
    try:
        with tx() as c:
            t=now(); cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(priv),0,topic,0,request['user']['id'],t)); cid=cur.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,request['user']['id'],t))
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'duplicate channel')
        raise
    return web.json_response({'channel':channel_obj(get_channel(cid))},status=201)
@routes.post('/api/channels/{id}/join')
async def join(request):
    c=get_channel(as_id(request.match_info['id'])); not_archived(c)
    uid=request['user']['id']
    if c['is_dm']:
        if not is_ch_member(uid,c['id']): fail(403,'not a DM member')
        return web.json_response({'channel':channel_obj(c)})
    w=db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone(); role=role_of(uid,w['id'])
    if c['is_private']:
        if is_ch_member(uid,c['id']): return web.json_response({'channel':channel_obj(c)})
        fail(403,'private channel')
    if not role:
        if w['join_mode']!='open': fail(403,'not member')
        with tx() as x:x.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
        role='member'
    if role=='guest': fail(403,'guest cannot join')
    if not is_ch_member(uid,c['id']):
        with tx() as x:
            x.execute('INSERT INTO channel_members VALUES(?,?,?)',(c['id'],uid,now()))
            emit(x,c['id'],'member.joined',{'user_id':uid,'user':user_obj(request['user'])})
    return web.json_response({'channel':channel_obj(c)})
@routes.patch('/api/channels/{id}')
async def patch_channel(request):
    c=get_channel(as_id(request.match_info['id'])); uid=request['user']['id']; w=db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    not_archived(c)
    if not (is_ch_member(uid,c['id']) or w['owner_id']==uid):fail(403,'forbidden')
    b=await parse_body(request)
    if 'topic' in b and (b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250):fail(400,'invalid topic')
    if 'topic' in b:
        with tx() as x:
            x.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],c['id']))
            emit(x,c['id'],'channel.updated',{'channel':channel_obj(x.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
    return web.json_response({'channel':channel_obj(get_channel(c['id']))})
@routes.post('/api/channels/{id}/leave')
async def leave(request):
    c=get_channel(as_id(request.match_info['id']))
    if not is_ch_member(request['user']['id'],c['id']):
        w=db().execute('SELECT join_mode FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
        if c['is_private'] or (w and w['join_mode']=='invite_only' and not role_of(request['user']['id'],c['workspace_id'])):fail(404,'channel not found')
    with tx() as x:
        cur=x.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(c['id'],request['user']['id']))
        if cur.rowcount:
            emit(x,c['id'],'member.left',{'user_id':request['user']['id'],'user':user_obj(request['user'])})
    return web.json_response({'channel':channel_obj(c)})
@routes.get('/api/channels/{id}/members')
async def channel_members(request):
    c=get_channel(as_id(request.match_info['id'])); need_access(request['user']['id'],c['id'])
    rows=db().execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(c['id'],)).fetchall()
    return web.json_response({'members':[user_obj(x) for x in rows]})
async def archive_common(request, value):
    c=get_channel(as_id(request.match_info['id'])); w=db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    if request['user']['id']!=w['owner_id']:fail(403,'forbidden')
    if bool(c['is_archived']) != bool(value):
        with tx() as x:
            x.execute('UPDATE channels SET is_archived=? WHERE id=?',(value,c['id']))
            kind='channel.archived' if value else 'channel.unarchived'
            emit(x,c['id'],kind,{'channel':channel_obj(x.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
    return web.json_response({'channel':channel_obj(get_channel(c['id']))})
@routes.post('/api/channels/{id}/archive')
async def archive(request): return await archive_common(request,1)
@routes.post('/api/channels/{id}/unarchive')
async def unarchive(request): return await archive_common(request,0)
@routes.get('/api/channels/{id}/read')
async def get_read(request):
    c=get_channel(as_id(request.match_info['id']));need_access(request['user']['id'],c['id'])
    return web.json_response({'read_state':read_state(request['user']['id'],c['id'])})
@routes.post('/api/channels/{id}/read')
async def post_read(request):
    c=get_channel(as_id(request.match_info['id']));need_access(request['user']['id'],c['id']);b=await parse_body(request);n=b.get('last_read_event_id')
    if not is_int(n) or n<0:fail(400,'invalid read state')
    with tx() as x:
        old=x.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(request['user']['id'],c['id'])).fetchone()
        if not old:x.execute('INSERT INTO read_state VALUES(?,?,?)',(request['user']['id'],c['id'],n))
        elif n>old['last_read_event_id']:x.execute('UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(n,request['user']['id'],c['id']))
    return web.json_response({'read_state':read_state(request['user']['id'],c['id'])})

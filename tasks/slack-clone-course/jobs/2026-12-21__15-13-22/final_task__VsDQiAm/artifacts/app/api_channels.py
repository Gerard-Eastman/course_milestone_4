import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,channel_obj,role_of,emit,user_obj,not_archived,need_access
routes=web.RouteTableDef()
def get_channel(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(uid,cid):
    return db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone() is not None
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
    w=db().execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: fail(404,'workspace not found')
    role=role_of(req['user']['id'],w['id'])
    if not role: fail(403,'forbidden')
    b=await parse_body(req); name=b.get('name'); private=b.get('is_private',False); private=False if private is None else private; topic=b.get('topic') or ''
    if role=='guest' or (private is True and role not in ('owner','admin')): fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
    try:
        with tx() as c:
            t=now(); cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic,created_by,created_at) VALUES(?,?,?,?,?,?)',(w['id'],name,int(private),topic,req['user']['id'],t)).lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],t))
            r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'channel exists')
        raise
    return web.json_response({'channel':channel_obj(r)},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    cid=int(req.match_info['id']); ch=not_archived(get_channel(cid)); uid=req['user']['id']; role=role_of(uid,ch['workspace_id'])
    if ch['is_private']:
        if is_ch_member(uid,cid):
            return web.json_response({'channel':channel_obj(ch)})
        fail(403,'forbidden')
    if role=='guest': fail(403,'forbidden')
    if not role:
        w=db().execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if ch['is_private'] or w['join_mode']!='open': fail(403,'forbidden')
    with tx() as c:
        t=now()
        if not role:c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(ch['workspace_id'],uid,'member',t))
        if not is_ch_member(uid,cid):
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
            emit(c,cid,'member.joined',{'user_id':uid,'user':user_obj(req['user'])})
    return web.json_response({'channel':channel_obj(get_channel(cid))})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    ch=get_channel(int(req.match_info['id'])); uid=req['user']['id']; not_archived(ch)
    if not (is_ch_member(uid,ch['id']) or role_of(uid,ch['workspace_id'])=='owner'): fail(403,'forbidden')
    b=await parse_body(req)
    if 'topic' in b:
        if not isinstance(b['topic'],str) or len(b['topic'])>250: fail(400,'invalid topic')
        with tx() as c:c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
    return web.json_response({'channel':channel_obj(get_channel(ch['id']))})

@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    ch=get_channel(int(req.match_info['id'])); uid=req['user']['id']
    with tx() as c:c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid))
    return web.json_response({'channel':channel_obj(ch)})

@routes.post('/api/channels/{id:[0-9]+}/members')
async def add_member(req):
    ch=get_channel(int(req.match_info['id'])); need_access(req['user']['id'],ch['id'])
    b=await parse_body(req); name=b.get('username')
    if not isinstance(name,str) or not name: fail(400,'invalid username')
    u=db().execute('SELECT * FROM users WHERE username=?',(name,)).fetchone()
    if not u: fail(404,'user not found')
    if not db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone(): fail(403,'forbidden')
    with tx() as c:
        c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],u['id'],now()))
    return web.json_response({'channel':channel_obj(get_channel(ch['id']))})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    ch=get_channel(int(req.match_info['id'])); need_access(req['user']['id'],ch['id'])
    rows=db().execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.user_id',(ch['id'],)).fetchall()
    return web.json_response({'members':[user_obj(r) for r in rows]})

async def _archive(req,value):
    ch=get_channel(int(req.match_info['id'])); uid=req['user']['id']
    if role_of(uid,ch['workspace_id'])!='owner': fail(403,'forbidden')
    with tx() as c:c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),ch['id']))
    return web.json_response({'channel':channel_obj(get_channel(ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await _archive(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await _archive(req,False)

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    cid=int(req.match_info['id']); need_access(req['user']['id'],cid)
    from core import read_state
    return web.json_response({'read_state':read_state(req['user']['id'],cid)})

@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    cid=int(req.match_info['id']); need_access(req['user']['id'],cid)
    b=await parse_body(req); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,'invalid last_read_event_id')
    from core import read_state
    old=read_state(req['user']['id'],cid)['last_read_event_id']
    if n>old:
        with tx() as c:
            c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(req['user']['id'],cid,n))
    return web.json_response({'read_state':read_state(req['user']['id'],cid)})

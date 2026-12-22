import re
from aiohttp import web
from core import *
routes=web.RouteTableDef()
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); role=role_of(c,w['id'],req['user']['id'])
    if not role or role=='guest': fail(403,'forbidden')
    b=await parse_body(req); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if topic is None: topic=''
    if private is True and role not in ('owner','admin'): fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): fail(400,'invalid name')
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
    ctime=now()
    try:
        with tx(c):
            c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,req['user']['id'],ctime))
            cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],ctime))
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'channel already exists')
        raise
    return web.json_response({'channel':channel_obj(get_channel(c,cid))},status=201)

@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); not_archived(ch)
    uid=req['user']['id']
    if ch['is_dm']:
        if is_ch_member(c,ch['id'],uid): return web.json_response({'channel':channel_obj(ch)})
        fail(403,'forbidden')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); role=role_of(c,w['id'],uid)
    if ch['is_private']:
        if is_ch_member(c,ch['id'],uid): return web.json_response({'channel':channel_obj(ch)})
        fail(403,'forbidden')
    if not role:
        if w['join_mode']!='open': fail(403,'forbidden')
        with tx(c): c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
        role='member'
    if role=='guest': fail(403,'forbidden')
    with tx(c):
        cur=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,now()))
        if cur.rowcount:
            emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(req['user'])})
    return web.json_response({'channel':channel_obj(ch)})
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); not_archived(ch)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); uid=req['user']['id']
    if not is_ch_member(c,ch['id'],uid) and w['owner_id']!=uid: fail(403,'forbidden')
    b=await parse_body(req)
    if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250): fail(400,'invalid topic')
    if 'topic' in b:
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(get_channel(c,ch['id']))})
    return web.json_response({'channel':channel_obj(get_channel(c,ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); uid=req['user']['id']
    if not can_reach(c,uid,ch): fail(404,'channel not found')
    with tx(c):
        cur=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid))
        if cur.rowcount: emit(c,ch['id'],'member.left',{'user_id':uid,'user':user_obj(req['user'])})
    return web.json_response({'channel':channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); need_access(c,req['user']['id'],ch)
    rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall()
    return web.json_response({'members':[user_obj(x) for x in rows]})
async def channel_admin_toggle(req,archived):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    if bool(ch['is_archived']) == bool(archived):
        return web.json_response({'channel':channel_obj(ch)})
    with tx(c):
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(archived),ch['id']))
        emit(c,ch['id'],'channel.archived' if archived else 'channel.unarchived',{'channel':channel_obj(get_channel(c,ch['id']))})
    return web.json_response({'channel':channel_obj(get_channel(c,ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await channel_admin_toggle(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await channel_admin_toggle(req,False)
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); need_access(c,req['user']['id'],ch)
    return web.json_response({'read_state':read_state(c,req['user']['id'],ch['id'])})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); need_access(c,req['user']['id'],ch); b=await parse_body(req); n=b.get('last_read_event_id')
    if not is_int(n) or n<0: fail(400,'invalid last_read_event_id')
    old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(req['user']['id'],ch['id'])).fetchone()
    if not old or n>old['last_read_event_id']:
        with tx(c): c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(req['user']['id'],ch['id'],n))
    return web.json_response({'read_state':read_state(c,req['user']['id'],ch['id'])})

from aiohttp import web
import core
routes=web.RouteTableDef()
def err(msg,status=400): raise core.APIError(status,msg)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(request):
    cid=int(request.match_info['id']); ch=core.get_channel(cid); uid=request['user']['id']
    core.not_archived(ch)
    if ch['is_dm']:
        if not core.is_ch_member(uid,cid): err('forbidden',403)
        return web.json_response({'channel':core.channel_obj(ch)})
    w=core.get_ws(ch['workspace_id']); role=core.role_of(uid,w['id'])
    if ch['is_private'] and not core.is_ch_member(uid,cid): err('forbidden',403)
    if role=='guest': err('forbidden',403)
    if not role:
        if w['join_mode']!='open' or ch['is_private']: err('forbidden',403)
        with core.tx() as c:
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
            c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,core.now()))
            core.emit(c,cid,'member.joined',{'user_id':uid,'user':core.user_obj(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())})
    elif not core.is_ch_member(uid,cid):
        with core.tx() as c:
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,core.now()))
            core.emit(c,cid,'member.joined',{'user_id':uid,'user':core.user_obj(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())})
    return web.json_response({'channel':core.channel_obj(core.get_channel(cid))})
@routes.post('/api/channels/{id:[0-9]+}/members')
async def add_member(request):
    ch=core.get_channel(int(request.match_info['id'])); uid=request['user']['id']
    if not core.can_access(uid,ch['id']): err('forbidden',403)
    b=await core.parse_body(request); target=core.as_id(b.get('user_id'))
    if not target or not core.role_of(target,ch['workspace_id']): err('user not found',404)
    with core.tx() as c: c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],target,core.now()))
    return web.json_response({'channel':core.channel_obj(ch)})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(request):
    ch=core.get_channel(int(request.match_info['id'])); uid=request['user']['id']
    core.not_archived(ch)
    w=core.get_ws(ch['workspace_id'])
    if not core.is_ch_member(uid,ch['id']) and w['owner_id']!=uid: err('forbidden',403)
    b=await core.parse_body(request)
    if 'topic' in b and (b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250): err('invalid topic')
    with core.tx() as c:
        if 'topic' in b: c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
        ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit(c,ch['id'],'channel.updated',{'channel':core.channel_obj(ch)})
    return web.json_response({'channel':core.channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(request):
    ch=core.get_channel(int(request.match_info['id'])); uid=request['user']['id']
    with core.tx() as c:
        removed=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).rowcount
        if removed:
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
            core.emit(c,ch['id'],'member.left',{'user_id':uid,'user':core.user_obj(u)})
    return web.json_response({'channel':core.channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(request):
    ch=core.get_channel(int(request.match_info['id'])); core.need_access(request['user']['id'],ch['id'])
    rows=core.db().execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall()
    return web.json_response({'members':[core.user_obj(x) for x in rows]})
async def set_archive(request,value):
    ch=core.get_channel(int(request.match_info['id'])); w=core.get_ws(ch['workspace_id'])
    if request['user']['id']!=w['owner_id']: err('forbidden',403)
    with core.tx() as c:
        changed=bool(ch['is_archived']) != bool(value)
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),ch['id']))
        fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        if changed:
            kind='channel.archived' if value else 'channel.unarchived'
            core.emit(c,ch['id'],kind,{'channel':core.channel_obj(fresh)})
    return web.json_response({'channel':core.channel_obj(fresh)})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(request): return await set_archive(request,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(request): return await set_archive(request,False)

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(request):
    cid=int(request.match_info['id']); core.need_access(request['user']['id'],cid)
    return web.json_response({'read_state':core.read_state(request['user']['id'],cid)})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(request):
    cid=int(request.match_info['id']); core.need_access(request['user']['id'],cid)
    b=await core.parse_body(request); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: err('invalid last_read_event_id')
    uid=request['user']['id']
    with core.tx() as c:
        old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
        if old is None: c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(uid,cid,n))
        elif n>old['last_read_event_id']: c.execute('UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(n,uid,cid))
    return web.json_response({'read_state':core.read_state(uid,cid)})

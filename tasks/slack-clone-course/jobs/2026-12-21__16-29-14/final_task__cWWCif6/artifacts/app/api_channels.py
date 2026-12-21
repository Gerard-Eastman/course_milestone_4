from aiohttp import web
import re,core
routes=web.RouteTableDef()
def ch(cid):
    r=core.db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: core.fail(404,'channel not found')
    return r
@routes.post('/api/workspaces/{slug}/channels')
async def create(req):
    w=core.db().execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: core.fail(404,'workspace not found')
    role=core.role_of(req['user']['id'],w['id'])
    if role not in ('owner','admin','member'): core.fail(403,'forbidden')
    b=core.parse_body(await req.read()); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if topic is None: topic=''
    if private is True and role not in ('owner','admin'): core.fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: core.fail(400,'invalid channel')
    t=core.now()
    with core.tx() as c:
        c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,req['user']['id'],t))
        cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],t))
        r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return web.json_response({'channel':core.channel_obj(r)},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    cid=int(req.match_info['id']); c=ch(cid); uid=req['user']['id']; existing=core.db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
    if c['is_dm']:
        if not existing: core.fail(403,'forbidden')
        return web.json_response({'channel':core.channel_obj(c)})
    w=core.db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    role=core.role_of(uid,w['id'])
    if c['is_archived']: core.fail(423,'channel archived')
    if c['is_private']:
        if not existing: core.fail(403,'forbidden')
        return web.json_response({'channel':core.channel_obj(c)})
    if not role:
        if w['join_mode']!='open': core.fail(403,'forbidden')
        with core.tx() as x: x.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
        role='member'
    if role=='guest': core.fail(403,'forbidden')
    if not existing:
        with core.tx() as x:
            x.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,core.now()))
            u=x.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); core.emit(x,cid,'member.joined',{'user_id':uid,'user':core.user_obj(u)})
    return web.json_response({'channel':core.channel_obj(ch(cid))})
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    cid=int(req.match_info['id']); c=ch(cid); uid=req['user']['id']
    if c['is_archived']: core.fail(423,'channel archived')
    w=core.db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    if not core.is_ch_member(uid,cid) and not (w['owner_id']==uid): core.fail(403,'forbidden')
    b=core.parse_body(await req.read())
    if 'topic' in b:
        if not isinstance(b['topic'],str) or len(b['topic'])>250: core.fail(400,'invalid topic')
        with core.tx() as x:
            x.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],cid))
            core.emit(x,cid,'channel.updated',{'channel':core.channel_obj(x.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
    return web.json_response({'channel':core.channel_obj(ch(cid))})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    cid=int(req.match_info['id']); c=ch(cid)
    with core.tx() as x:
        cur=x.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,req['user']['id']))
        if cur.rowcount: core.emit(x,cid,'member.left',{'user_id':req['user']['id'],'user':core.user_obj(req['user'])})
    return web.json_response({'channel':core.channel_obj(ch(cid))})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    cid=int(req.match_info['id']); core.need_access(req['user']['id'],cid)
    rows=core.db().execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(cid,)).fetchall()
    return web.json_response({'members':[core.user_obj(x) for x in rows]})
async def set_archive(req,value):
    cid=int(req.match_info['id']); c=ch(cid)
    w=core.db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
    changed=bool(c['is_archived']) != bool(value)
    with core.tx() as x:
        x.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),cid))
        if changed:
            nc=x.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            core.emit(x,cid,'channel.archived' if value else 'channel.unarchived',{'channel':core.channel_obj(nc)})
    return web.json_response({'channel':core.channel_obj(ch(cid))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await set_archive(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await set_archive(req,False)
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    cid=int(req.match_info['id']); core.need_access(req['user']['id'],cid)
    return web.json_response({'read_state':core.read_state(req['user']['id'],cid)})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    cid=int(req.match_info['id']); core.need_access(req['user']['id'],cid); b=core.parse_body(await req.read()); n=b.get('last_read_event_id')
    if not core.is_int(n) or n<0: core.fail(400,'invalid read state')
    with core.tx() as x:
        old=x.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(req['user']['id'],cid)).fetchone()
        if not old: x.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(req['user']['id'],cid,n))
        elif n>old['last_read_event_id']: x.execute('UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(n,req['user']['id'],cid))
    return web.json_response({'read_state':core.read_state(req['user']['id'],cid)})

from aiohttp import web
import core
routes=web.RouteTableDef()
def getc(c,cid):
    r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: core.fail(404,'channel not found')
    return r
def need(c,ch,uid):
    if not core.can_access(c,ch,uid): core.fail(403,'forbidden')
def member_users(c,cid):
    return [core.user_obj(x) for x in c.execute('SELECT u.* FROM channel_members m JOIN users u ON u.id=m.user_id WHERE m.channel_id=? ORDER BY u.id',(cid,))]
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch(req):
    c=core.db(); ch=getc(c,int(req.match_info['id'])); core.not_archived(ch)
    uid=req['user']['id']; w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
    if not cm and w['owner_id']!=uid: core.fail(403,'forbidden')
    b=core.parse_body(await req.read())
    if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250): core.fail(400,'invalid topic')
    if 'topic' in b and b['topic'] is not None:
        with core.tx() as x:
            x.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
            ch=x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit(x,ch['id'],'channel.updated',{'channel':core.channel_obj(ch)})
        ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    return web.json_response({'channel':core.channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    c=core.db(); ch=getc(c,int(req.match_info['id'])); uid=req['user']['id']
    with core.tx() as x:
        removed=x.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).rowcount
        if removed:
            u=x.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
            core.emit(x,ch['id'],'member.left',{'user_id':uid,'user':core.user_obj(u)})
    return web.json_response({'channel':core.channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def members(req):
    c=core.db(); ch=getc(c,int(req.match_info['id'])); need(c,ch,req['user']['id'])
    return web.json_response({'members':member_users(c,ch['id'])})
async def arch(req, value):
    c=core.db(); ch=getc(c,int(req.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
    with core.tx() as x:
        changed=x.execute('UPDATE channels SET is_archived=? WHERE id=? AND is_archived!=?',(int(value),ch['id'],int(value))).rowcount
        ch=x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        if changed: core.emit(x,ch['id'],'channel.archived' if value else 'channel.unarchived',{'channel':core.channel_obj(ch)})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    return web.json_response({'channel':core.channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await arch(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await arch(req,False)
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    c=core.db(); x=getc(c,int(req.match_info['id'])); core.need_access(c,x,req['user']['id'])
    return web.json_response({'read_state':core.read_state(c,req['user']['id'],x['id'])})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    c=core.db(); x=getc(c,int(req.match_info['id'])); core.need_access(c,x,req['user']['id'])
    b=core.parse_body(await req.read()); n=b.get('last_read_event_id')
    if not core.is_int(n) or n<0: core.fail(400,'invalid read state')
    with core.tx() as z:
        old=z.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(req['user']['id'],x['id'])).fetchone()
        if not old:z.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(req['user']['id'],x['id'],n))
        elif n>old['last_read_event_id']:z.execute('UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(n,req['user']['id'],x['id']))
    return web.json_response({'read_state':core.read_state(c,req['user']['id'],x['id'])})

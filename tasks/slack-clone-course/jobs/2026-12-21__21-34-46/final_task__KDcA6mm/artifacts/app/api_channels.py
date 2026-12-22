import re
from aiohttp import web
from core import db,tx,now,parse_body,channel_obj,role_of,user_obj,emit
routes=web.RouteTableDef()
class Locked(web.HTTPException):
    status_code=423
    reason='Locked'
def err(s,m):
    cls={400:web.HTTPBadRequest,403:web.HTTPForbidden,404:web.HTTPNotFound,409:web.HTTPConflict,423:Locked}.get(s,web.HTTPBadRequest)
    raise cls(text='{"error":"'+m+'"}',content_type='application/json')
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
    x=parse_body(await request.read()); name=x.get('name'); private=x.get('is_private'); private=False if private is None else private; topic=x.get('topic') or ''
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w:err(404,'not found')
    role=role_of(c,w['id'],request['user']['id'])
    if role not in ('owner','admin','member'):err(403,'forbidden')
    if role=='member' and private:err(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250:err(400,'invalid channel')
    try:
        with tx(c):
            c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,request['user']['id'],now()))
            ch=c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone()
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],request['user']['id'],now()))
        return web.json_response({'channel':channel_obj(ch)},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e):err(409,'channel exists')
        raise
    finally:c.close()
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(request):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not ch: err(404,'not found')
    if ch['is_archived']: err(423,'archived')
    uid=request['user']['id']; already=bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone())
    if ch['is_dm']:
        if not already: err(403,'forbidden')
        c.close(); return web.json_response({'channel':channel_obj(ch)})
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    role=role_of(c,w['id'],uid)
    if ch['is_private']:
        if not already: err(403,'forbidden')
        c.close(); return web.json_response({'channel':channel_obj(ch)})
    if not role:
        if w['join_mode']!='open': err(403,'forbidden')
        with tx(c): c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
        role='member'
    if role=='guest': err(403,'forbidden')
    if not already:
        with tx(c):
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,now()))
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
            emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(u)})
    c.close(); return web.json_response({'channel':channel_obj(ch)})
from core import can_access, is_ch_member,can_reach
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(request):
    x=parse_body(await request.read()); c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not ch: err(404,'not found')
    if ch['is_archived']: err(423,'archived')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if not is_ch_member(c,ch['id'],request['user']['id']) and w['owner_id']!=request['user']['id']: err(403,'forbidden')
    if 'topic' in x and (x['topic'] is None or not isinstance(x['topic'],str) or len(x['topic'])>250): err(400,'invalid topic')
    if 'topic' in x:
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(x['topic'],ch['id']))
            ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(ch2)})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); c.close()
    return web.json_response({'channel':channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(request):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not ch: err(404,'not found')
    if not can_reach(c,ch,request['user']['id']): err(404,'not found')
    removed=is_ch_member(c,ch['id'],request['user']['id'])
    if removed:
        with tx(c):
            c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],request['user']['id']))
            u=c.execute('SELECT * FROM users WHERE id=?',(request['user']['id'],)).fetchone()
            emit(c,ch['id'],'member.left',{'user_id':request['user']['id'],'user':user_obj(u)})
    c.close(); return web.json_response({'channel':channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(request):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not ch: err(404,'not found')
    if not can_access(c,ch['id'],request['user']['id']): err(403,'forbidden')
    rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall()
    out=[user_obj(r) for r in rows]; c.close(); return web.json_response({'members':out})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(request):
    return await set_archive(request,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(request):
    return await set_archive(request,False)
async def set_archive(request,value):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not ch: err(404,'not found')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=request['user']['id']: err(403,'forbidden')
    changed=bool(ch['is_archived']) != bool(value)
    if changed:
        with tx(c):
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),ch['id']))
            ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.archived' if value else 'channel.unarchived',{'channel':channel_obj(ch2)})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); c.close()
    return web.json_response({'channel':channel_obj(ch)})

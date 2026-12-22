import re
from aiohttp import web
from core import *
routes=web.RouteTableDef()
@routes.post('/api/workspaces/{slug}/channels')
async def create(req):
    c=db(); w=get_ws(c,req.match_info['slug']); uid=req['user']['id']; role=role_of(c,w['id'],uid)
    if not role or role=='guest': c.close(); fail(403,'forbidden')
    b=await parse_body(req); name=b.get('name'); priv=b.get('is_private',False); topic=b.get('topic','')
    if priv is None: priv=False
    if topic is None: topic=''
    if priv is True and role not in ('owner','admin'): c.close(); fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: c.close(); fail(400,'invalid channel')
    if priv and role not in ('owner','admin'): c.close(); fail(403,'forbidden')
    try:
        with tx(c):
            t=now(); x=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(priv),0,topic,0,uid,t)); cid=x.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
        ch=channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()); return web.json_response({'channel':ch},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'channel exists')
        raise
    finally: c.close()
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); not_archived(ch); uid=req['user']['id']
    if ch['is_dm']:
        if not is_ch_member(c,ch['id'],uid): c.close(); fail(403,'forbidden')
        c.close(); return web.json_response({'channel':channel_obj(ch)})
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); role=role_of(c,w['id'],uid)
    if ch['is_private'] and not is_ch_member(c,ch['id'],uid): c.close(); fail(403,'private channel')
    if role is None:
        if w['join_mode']!='open' or ch['is_private']: c.close(); fail(403,'forbidden')
        with tx(c):
            t=now(); c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',t)); c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,t))
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
            emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(u)})
    elif role=='guest': c.close(); fail(403,'forbidden')
    else:
        with tx(c):
            q=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,now()))
            if q.rowcount:
                u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
                emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(u)})
    c.close(); return web.json_response({'channel':channel_obj(ch)})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); not_archived(ch); uid=req['user']['id']; w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if not is_ch_member(c,ch['id'],uid) and w['owner_id']!=uid: c.close(); fail(403,'forbidden')
    b=await parse_body(req)
    if 'topic' in b:
        if b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250: c.close(); fail(400,'invalid topic')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(ch)})
    c.close(); return web.json_response({'channel':channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); uid=req['user']['id']
    if not can_reach(c,ch,uid): c.close(); fail(404,'unknown channel')
    with tx(c):
        q=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid))
        if q.rowcount:
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
            emit(c,ch['id'],'member.left',{'user_id':uid,'user':user_obj(u)})
    c.close(); return web.json_response({'channel':channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id'])
    rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall(); c.close()
    return web.json_response({'members':[user_obj(x) for x in rows]})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    with tx(c):
        if not ch['is_archived']:
            c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.archived',{'channel':channel_obj(ch)})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); c.close(); return web.json_response({'channel':channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    with tx(c):
        if ch['is_archived']:
            c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.unarchived',{'channel':channel_obj(ch)})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); c.close(); return web.json_response({'channel':channel_obj(ch)})

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id']); out=read_state(c,req['user']['id'],ch['id']); c.close(); return web.json_response({'read_state':out})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id']); b=await parse_body(req); n=b.get('last_read_event_id')
    if not is_int(n) or n<0: c.close(); fail(400,'invalid read state')
    old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(req['user']['id'],ch['id'])).fetchone()
    if old and old['last_read_event_id']>head(c,ch['id']):
        old=None
    if not old or n>old['last_read_event_id']:
        with tx(c):
            c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(req['user']['id'],ch['id'],n))
    out=read_state(c,req['user']['id'],ch['id']); c.close(); return web.json_response({'read_state':out})

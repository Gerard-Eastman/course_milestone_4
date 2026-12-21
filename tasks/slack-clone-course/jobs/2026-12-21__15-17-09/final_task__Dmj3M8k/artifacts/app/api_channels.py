import re
from aiohttp import web
from core import *
routes=web.RouteTableDef()
def j(x,status=200): return web.json_response(x,status=status)
@routes.post('/api/workspaces/{slug}/channels')
async def create(req):
    w=get_ws(req.match_info['slug']); role=role_of(req['user']['id'],w['id'])
    if role not in ('owner','admin','member'): fail(403,'forbidden')
    b=await parse_body(req); name=b.get('name'); priv=b.get('is_private',False); topic=b.get('topic','')
    if priv is None: priv=False
    if topic is None: topic=''
    if priv is True and role in ('member','guest'): fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
    t=now()
    with tx() as c:
        cid=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w['id'],name,int(priv),0,topic,0,req['user']['id'],t)).lastrowid
        c.execute('insert into channel_members values(?,?,?)',(cid,req['user']['id'],t))
    return j({'channel':channel_obj(CONN.execute('select * from channels where id=?',(cid,)).fetchone())},201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    c=get_channel(int(req.match_info['id'])); uid=req['user']['id']; role=role_of(uid,c['workspace_id'])
    not_archived(c)
    if c['is_private']:
        if not is_ch_member(uid,c['id']): fail(403,'forbidden')
        return j({'channel':channel_obj(c)})
    if not role:
        w=CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
        if w['join_mode']!='open': fail(403,'forbidden')
        with tx() as x:x.execute('insert into members values(?,?,?,?)',(w['id'],uid,'member',now()))
        role='member'
    if role=='guest': fail(403,'forbidden')
    if not is_ch_member(uid,c['id']):
        with tx() as x:
            x.execute('insert into channel_members values(?,?,?)',(c['id'],uid,now()))
            u=user_by_id(uid)
            emit(x,c['id'],'member.joined',{'user_id':uid,'user':user_obj(u)})
    return j({'channel':channel_obj(c)})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    c=get_channel(int(req.match_info['id'])); not_archived(c)
    uid=req['user']['id']; w=CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if not is_ch_member(uid,c['id']) and w['owner_id']!=uid: fail(403,'forbidden')
    b=await parse_body(req)
    if 'topic' in b:
        topic=b['topic']
        if topic is None or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid topic')
        with tx() as x:
            x.execute('update channels set topic=? where id=?',(topic,c['id']))
            emit(x,c['id'],'channel.updated',{'channel':channel_obj(get_channel(c['id']))})
    return j({'channel':channel_obj(get_channel(c['id']))})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    c=get_channel(int(req.match_info['id']))
    with tx() as x:
        cur=x.execute('delete from channel_members where channel_id=? and user_id=?',(c['id'],req['user']['id']))
        if cur.rowcount:
            u=user_by_id(req['user']['id']); emit(x,c['id'],'member.left',{'user_id':u['id'],'user':user_obj(u)})
    return j({'channel':channel_obj(c)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    c=get_channel(int(req.match_info['id'])); need_access(req['user']['id'],c['id'])
    rows=CONN.execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=? order by u.id',(c['id'],)).fetchall()
    return j({'members':[user_obj(x) for x in rows]})
async def set_archive(req, value):
    c=get_channel(int(req.match_info['id']))
    w=CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    with tx() as x:
        old=bool(c['is_archived']); x.execute('update channels set is_archived=? where id=?',(int(value),c['id']))
        if old != bool(value): emit(x,c['id'],'channel.archived' if value else 'channel.unarchived',{'channel':channel_obj(get_channel(c['id']))})
    return j({'channel':channel_obj(get_channel(c['id']))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await set_archive(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await set_archive(req,False)

@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    c=get_channel(int(req.match_info['id']));need_access(req['user']['id'],c['id']);return j({'read_state':read_state(req['user']['id'],c['id'])})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    c=get_channel(int(req.match_info['id']));need_access(req['user']['id'],c['id']);b=await parse_body(req);n=b.get('last_read_event_id')
    if not is_int(n) or n<0: fail(400,'invalid read state')
    with tx() as x:x.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=max(last_read_event_id,excluded.last_read_event_id)',(req['user']['id'],c['id'],n))
    return j({'read_state':read_state(req['user']['id'],c['id'])})

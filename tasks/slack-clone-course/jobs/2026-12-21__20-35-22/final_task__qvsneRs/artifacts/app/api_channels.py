import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,channel_obj,role_of,as_id,emit,user_by_id,user_obj,not_archived
routes=web.RouteTableDef()
def ch(c,cid):
    r=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def ws(c,slug):
    r=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def ismember(c,cid,uid): return c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone()
@routes.post('/api/workspaces/{slug}/channels')
async def create(request):
    b=parse_body(await request.read()); c=db()
    try:
        w=ws(c,request.match_info['slug']); role=role_of(c,w['id'],request['user']['id'])
        if role not in ('owner','admin','member'): fail(403,'forbidden')
        name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
        if private is None: private=False
        if topic is None: topic=''
        if private is True and role not in ('owner','admin'): fail(403,'forbidden')
        if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): fail(400,'invalid name')
        if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
        if private and role not in ('owner','admin'): fail(403,'forbidden')
        with tx(c):
            t=now(); c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,request['user']['id'],t))
            cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?,?)',(cid,request['user']['id'],t))
            r=c.execute('select * from channels where id=?',(cid,)).fetchone()
        return web.json_response({'channel':channel_obj(r)},status=201)
    finally:c.close()
@routes.post('/api/channels/{id}/join')
async def join(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid); not_archived(x); uid=request['user']['id']
        if x['is_dm']:
            if not ismember(c,cid,uid): fail(403,'forbidden')
            return web.json_response({'channel':channel_obj(x)})
        w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone(); role=role_of(c,w['id'],uid)
        if x['is_private'] and not ismember(c,cid,uid): fail(403,'forbidden')
        if role is None:
            if w['join_mode']!='open' or x['is_private']: fail(403,'forbidden')
            with tx(c):
                c.execute('insert into members values(?,?,?,?)',(w['id'],uid,'member',now()))
                c.execute('insert into channel_members values(?,?,?)',(cid,uid,now()))
                emit(c,cid,'member.joined',{'user_id':uid,'user':user_obj(request['user'])})
        elif role=='guest': fail(403,'forbidden')
        elif not ismember(c,cid,uid):
            with tx(c):
                c.execute('insert into channel_members values(?,?,?)',(cid,uid,now()))
                emit(c,cid,'member.joined',{'user_id':uid,'user':user_obj(request['user'])})
        return web.json_response({'channel':channel_obj(x)})
    finally:c.close()
@routes.patch('/api/channels/{id}')
async def patch_channel(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid); not_archived(x); w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
        if not ismember(c,cid,request['user']['id']) and w['owner_id']!=request['user']['id']: fail(403,'forbidden')
        b=parse_body(await request.read())
        if 'topic' in b:
            if b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250: fail(400,'invalid topic')
            with tx(c):
                c.execute('update channels set topic=? where id=?',(b['topic'],cid))
                ch2=c.execute('select * from channels where id=?',(cid,)).fetchone()
                emit(c,cid,'channel.updated',{'channel':channel_obj(ch2)})
        return web.json_response({'channel':channel_obj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
    finally:c.close()
@routes.post('/api/channels/{id}/leave')
async def leave(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid)
        with tx(c):
            if ismember(c,cid,request['user']['id']):
                c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,request['user']['id']))
                emit(c,cid,'member.left',{'user_id':request['user']['id'],'user':user_obj(request['user'])})
        return web.json_response({'channel':channel_obj(x)})
    finally:c.close()
@routes.get('/api/channels/{id}/members')
async def channel_members(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid); __import__('core').need_access(c,x,request['user']['id'])
        rows=c.execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=? order by u.id',(cid,)).fetchall()
        return web.json_response({'members':[user_obj(r) for r in rows]})
    finally:c.close()
@routes.post('/api/channels/{id}/archive')
async def archive(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid); w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
        if w['owner_id']!=request['user']['id']: fail(403,'forbidden')
        if not x['is_archived']:
            with tx(c):
                c.execute('update channels set is_archived=1 where id=?',(cid,))
                ch2=c.execute('select * from channels where id=?',(cid,)).fetchone()
                emit(c,cid,'channel.archived',{'channel':channel_obj(ch2)})
        else: ch2=x
        return web.json_response({'channel':channel_obj(ch2)})
    finally:c.close()
@routes.post('/api/channels/{id}/unarchive')
async def unarchive(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid); w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
        if w['owner_id']!=request['user']['id']: fail(403,'forbidden')
        if x['is_archived']:
            with tx(c):
                c.execute('update channels set is_archived=0 where id=?',(cid,))
                ch2=c.execute('select * from channels where id=?',(cid,)).fetchone()
                emit(c,cid,'channel.unarchived',{'channel':channel_obj(ch2)})
        else: ch2=x
        return web.json_response({'channel':channel_obj(ch2)})
    finally:c.close()
@routes.get('/api/channels/{id}/read')
async def get_read(request):
    c=db()
    try:
        x=ch(c,as_id(request.match_info['id'])); __import__('core').need_access(c,x,request['user']['id'])
        return web.json_response({'read_state':__import__('core').read_state(c,request['user']['id'],x['id'])})
    finally:c.close()
@routes.post('/api/channels/{id}/read')
async def post_read(request):
    c=db()
    try:
        x=ch(c,as_id(request.match_info['id'])); __import__('core').need_access(c,x,request['user']['id']); b=parse_body(await request.read()); n=b.get('last_read_event_id')
        if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,'invalid read state')
        with tx(c):
            old=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(request['user']['id'],x['id'])).fetchone()
            if not old: c.execute('insert into read_state values(?,?,?)',(request['user']['id'],x['id'],n))
            elif n>old['last_read_event_id']: c.execute('update read_state set last_read_event_id=? where user_id=? and channel_id=?',(n,request['user']['id'],x['id']))
        return web.json_response({'read_state':__import__('core').read_state(c,request['user']['id'],x['id'])})
    finally:c.close()

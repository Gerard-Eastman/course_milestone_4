from aiohttp import web
import re
from core import db,tx,fail,parse_body,now,as_id,get_ws,get_channel,role_of,channel_obj,is_ch_member,emit,user_by_id,user_obj,need_access,can_reach
async def create_channel(req):
    b=await parse_body(req); private=b.get('is_private',False)
    if private is None: private=False
    c=db(); w=get_ws(c,req.match_info['slug']); role=role_of(c,w['id'],req['user']['id'])
    if role not in ('owner','admin','member') or (private is True and role not in ('owner','admin')): fail(403,'forbidden')
    name=b.get('name'); topic=b.get('topic','')
    if topic is None: topic=''
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): fail(400,'invalid name')
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,'invalid channel')
    try:
        with tx(c):
            cur=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,req['user']['id'],now())); cid=cur.lastrowid
            c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,req['user']['id'],now()))
        out=channel_obj(c.execute('select * from channels where id=?',(cid,)).fetchone()); c.close(); return web.json_response({'channel':out},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'channel exists')
        raise
async def join(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); 
    if ch['is_archived']: fail(423,'channel is archived')
    u=req['user']['id']
    if ch['is_dm']:
        if is_ch_member(c,ch,u):
            c.close(); return web.json_response({'channel':channel_obj(ch)})
        fail(403,'forbidden')
    w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone(); role=role_of(c,w['id'],u)
    if ch['is_private']:
        if is_ch_member(c,ch,u): c.close(); return web.json_response({'channel':channel_obj(ch)})
        fail(403,'forbidden')
    if not role:
        if w['join_mode']!='open': fail(403,'forbidden')
        with tx(c): c.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],u,'member',now()))
        role='member'
    if role=='guest': fail(403,'forbidden')
    if not is_ch_member(c,ch,u):
        with tx(c):
            c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(ch['id'],u,now()))
            emit(c,ch['id'],'member.joined',{'user_id':u,'user':user_obj(user_by_id(c,u))})
    c.close(); return web.json_response({'channel':channel_obj(ch)})
async def patch_channel(req):
    c=db(); ch=get_channel(c,int(req.match_info['id']))
    if ch['is_archived']: fail(423,'channel is archived')
    w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    if not is_ch_member(c,ch,req['user']['id']) and w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    b=await parse_body(req)
    if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250): fail(400,'invalid topic')
    with tx(c):
        if 'topic' in b: c.execute('update channels set topic=? where id=?',(b['topic'],ch['id']))
        r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        emit(c,ch['id'],'channel.updated',{'channel':channel_obj(r)})
    r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone(); c.close(); return web.json_response({'channel':channel_obj(r)})
async def leave(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); u=req['user']['id']
    if not can_reach(c,ch,u): fail(404,'channel not found')
    with tx(c):
        removed=c.execute('delete from channel_members where channel_id=? and user_id=?',(ch['id'],u)).rowcount
        if removed: emit(c,ch['id'],'member.left',{'user_id':u,'user':user_obj(user_by_id(c,u))})
    c.close(); return web.json_response({'channel':channel_obj(ch)})
async def channel_members(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id'])
    rows=c.execute('select u.* from channel_members m join users u on u.id=m.user_id where m.channel_id=? order by u.id',(ch['id'],))
    out=[user_obj(x) for x in rows]; c.close(); return web.json_response({'members':out})
async def archive(req):
    return await set_archive(req,True)
async def unarchive(req):
    return await set_archive(req,False)
async def set_archive(req,value):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    with tx(c):
        changed=bool(ch['is_archived']) != bool(value)
        c.execute('update channels set is_archived=? where id=?',(int(value),ch['id']))
        r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        if changed: emit(c,ch['id'],'channel.archived' if value else 'channel.unarchived',{'channel':channel_obj(r)})
    r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone(); c.close(); return web.json_response({'channel':channel_obj(r)})
async def get_read(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id'])
    from core import read_state
    out=read_state(c,ch['id'],req['user']['id']); c.close(); return web.json_response({'read_state':out})
async def post_read(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id'])
    b=await parse_body(req); n=b.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,'invalid read state')
    old=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(req['user']['id'],ch['id'])).fetchone()
    if not old or n>old['last_read_event_id']:
        with tx(c): c.execute('insert or replace into read_state(user_id,channel_id,last_read_event_id) values(?,?,?)',(req['user']['id'],ch['id'],n))
    from core import read_state
    out=read_state(c,ch['id'],req['user']['id']); c.close(); return web.json_response({'read_state':out})
def add_channel_member(c,ch,u):
    if is_ch_member(c,ch,u): return False
    c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(ch['id'],u,now()))
    emit(c,ch['id'],'member.joined',{'user_id':u,'user':user_obj(user_by_id(c,u))})
    return True

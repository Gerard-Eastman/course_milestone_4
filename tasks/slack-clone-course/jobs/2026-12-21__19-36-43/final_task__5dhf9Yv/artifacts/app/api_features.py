from aiohttp import web
from core import *
routes=web.RouteTableDef()

@routes.post('/api/dms')
async def create_dm(request):
    uid=request['user']['id']
    b=await body(request)
    if 'user_id' not in b or as_id(b.get('user_id')) is None:
        raise ApiError(400,'invalid user_id')
    other=as_id(b['user_id'])
    if other==uid: raise ApiError(400,'cannot DM self')
    target=user_by_id(other)
    if not target: raise ApiError(404,'user not found')
    low,high=sorted((uid,other))
    name=f'dm:{low}:{high}'
    old=db.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
    if old: return web.json_response({'channel_id':old['id']})
    with tx():
        shared=db.execute('select min(a.workspace_id) wid from members a join members b on a.workspace_id=b.workspace_id where a.user_id=? and b.user_id=?',(uid,other)).fetchone()
        wid=shared['wid'] if shared and shared['wid'] is not None else 0
        t=now()
        cur=db.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,uid,t))
        cid=cur.lastrowid
        db.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,uid,t))
        db.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,other,t))
    return web.json_response({'channel_id':cid})

import re

def group_obj(r):
    ids=[x['user_id'] for x in db.execute('select user_id from group_members where group_id=? order by rowid',(r['id'],))]
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}

def group_ws_member(wid,uid):
    return db.execute('select 1 from members where workspace_id=? and user_id=?',(wid,uid)).fetchone() is not None

def validate_group_users(wid,values):
    if values is None: return []
    if not isinstance(values,list): raise ApiError(400,'invalid user_ids')
    out=[]
    for value in values:
        x=as_id(value)
        if x is None or x<=0 or not db.execute('select 1 from members where workspace_id=? and user_id=?',(wid,x)).fetchone() or x in out:
            raise ApiError(400,'invalid user_ids')
        out.append(x)
    return out

@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    w=get_ws(request.match_info['slug']); uid=request['user']['id']
    if not group_ws_member(w['id'],uid): raise ApiError(403,'forbidden')
    rows=db.execute('select * from groups_tbl where workspace_id=? order by id',(w['id'],)).fetchall()
    return web.json_response({'groups':[group_obj(r) for r in rows]})

@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    w=get_ws(request.match_info['slug']); uid=request['user']['id']
    if not group_ws_member(w['id'],uid): raise ApiError(403,'forbidden')
    b=await body(request); handle=b.get('handle')
    if not isinstance(handle,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',handle) or handle in ('channel','here'):
        raise ApiError(400,'invalid handle')
    name=b.get('name')
    if name is None: name=handle
    if not isinstance(name,str) or not name.strip() or len(name)>80: raise ApiError(400,'invalid name')
    values=b.get('user_ids')
    if values is None: ids=[]
    elif not isinstance(values,list): raise ApiError(400,'invalid user_ids')
    else:
        ids=[]
        for value in values:
            x=as_id(value)
            if x is None or x<=0 or x in ids or not db.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],x)).fetchone():
                raise ApiError(400,'invalid user_ids')
            ids.append(x)
    try:
        with tx():
            cur=db.execute('insert into groups_tbl(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],handle,name,uid))
            gid=cur.lastrowid
            for x in ids: db.execute('insert into group_members(group_id,user_id) values(?,?)',(gid,x))
        return web.json_response({'group':group_obj(db.execute('select * from groups_tbl where id=?',(gid,)).fetchone())},status=201)
    except sqlite3.IntegrityError:
        raise ApiError(409,'group exists')

@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    w=get_ws(request.match_info['slug']); uid=request['user']['id']
    r=db.execute('select * from groups_tbl where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not r: raise ApiError(404,'group not found')
    if r['creator_id']!=uid and w['owner_id']!=uid: raise ApiError(403,'forbidden')
    b=await body(request); name=r['name']
    if 'name' in b and b['name'] is not None:
        name=b['name']
        if not isinstance(name,str) or not name.strip() or len(name)>80: raise ApiError(400,'invalid name')
    ids=None
    if 'user_ids' in b: ids=validate_group_users(w['id'],b['user_ids'])
    with tx():
        db.execute('update groups_tbl set name=? where id=?',(name,r['id']))
        if ids is not None:
            db.execute('delete from group_members where group_id=?',(r['id'],))
            for x in ids: db.execute('insert into group_members(group_id,user_id) values(?,?)',(r['id'],x))
    return web.json_response({'group':group_obj(db.execute('select * from groups_tbl where id=?',(r['id'],)).fetchone())})

@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    w=get_ws(request.match_info['slug']); uid=request['user']['id']
    r=db.execute('select * from groups_tbl where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not r: return web.json_response({'deleted':True})
    if r['creator_id']!=uid and w['owner_id']!=uid: raise ApiError(403,'forbidden')
    with tx():
        db.execute('delete from group_members where group_id=?',(r['id'],))
        db.execute('delete from groups_tbl where id=?',(r['id'],))
    return web.json_response({'deleted':True})

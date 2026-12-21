import re
from aiohttp import web
import core
routes=web.RouteTableDef()
def obj(g):
    ids=[x['user_id'] for x in core.db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY user_id',(g['id'],)).fetchall()]
    return {'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids}
def workspace(request):
    return core.get_ws(request.match_info['slug'])
def ensure_member(uid,wid):
    if not core.role_of(uid,wid): core.fail(403,'forbidden')
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    w=workspace(request); ensure_member(request['user']['id'],w['id'])
    rows=core.db().execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    return web.json_response({'groups':[obj(x) for x in rows]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    w=workspace(request); uid=request['user']['id']; ensure_member(uid,w['id'])
    b=core.parse_body(await request.read()); handle=b.get('handle'); name=b.get('name'); ids=b.get('user_ids',[])
    if not isinstance(handle,str) or not re.fullmatch(r'[a-z0-9_-]{1,64}',handle): core.fail(400,'invalid handle')
    if not isinstance(name,str) or not name.strip() or len(name)>250: core.fail(400,'invalid name')
    if not isinstance(ids,list) or any(core.as_id(x) is None for x in ids): core.fail(400,'invalid user_ids')
    ids=list(dict.fromkeys(core.as_id(x) for x in ids))
    for x in ids:
        if not core.role_of(x,w['id']): core.fail(400,'user is not a workspace member')
    try:
        with core.tx() as c:
            gid=c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],handle,name,uid)).lastrowid
            for x in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,x))
    except Exception as e:
        if 'UNIQUE constraint failed' in str(e): core.fail(409,'group exists')
        raise
    return web.json_response({'group':obj(core.db().execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone())},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    w=workspace(request); uid=request['user']['id']
    g=core.db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not g: core.fail(404,'group not found')
    if uid!=g['creator_id'] and core.role_of(uid,w['id'])!='owner': core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); sets=[]; vals=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>250: core.fail(400,'invalid name')
        sets.append('name=?'); vals.append(b['name'])
    ids=None
    if 'user_ids' in b:
        ids=b['user_ids']
        if not isinstance(ids,list) or any(core.as_id(x) is None for x in ids): core.fail(400,'invalid user_ids')
        ids=list(dict.fromkeys(core.as_id(x) for x in ids))
        if any(not core.role_of(x,w['id']) for x in ids): core.fail(400,'user is not a workspace member')
    with core.tx() as c:
        if sets: c.execute('UPDATE groups SET '+','.join(sets)+' WHERE id=?',(*vals,g['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
            for x in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(g['id'],x))
    return web.json_response({'group':obj(core.db().execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    w=workspace(request); uid=request['user']['id']
    g=core.db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not g: return web.json_response({'deleted':True})
    if uid!=g['creator_id'] and core.role_of(uid,w['id'])!='owner': core.fail(403,'forbidden')
    with core.tx() as c:
        c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); c.execute('DELETE FROM groups WHERE id=?',(g['id'],))
    return web.json_response({'deleted':True})

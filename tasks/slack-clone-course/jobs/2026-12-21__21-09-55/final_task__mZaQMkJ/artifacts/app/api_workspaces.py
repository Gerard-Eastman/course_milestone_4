import re
from aiohttp import web
import core
routes=web.RouteTableDef()
def require_role(uid,wid,allowed=('owner','admin')):
    role=core.role_of(uid,wid)
    if role not in allowed: core.fail(403,'forbidden')
    return role
@routes.post('/api/workspaces')
async def create(request):
    b=core.parse_body(await request.read()); slug=b.get('slug'); name=b.get('name')
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): core.fail(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): core.fail(400,'invalid name')
    jm=b.get('join_mode','open')
    if jm is None: jm='open'
    if jm not in ('open','invite_only'): core.fail(400,'invalid join_mode')
    uid=request['user']['id']; t=core.now()
    with core.tx():
        w=core.CONN.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,uid,jm,t))
        wid=w.lastrowid
        core.CONN.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(wid,uid,'owner',t))
        c=core.CONN.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t))
        cid=c.lastrowid
        core.CONN.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,uid,t))
    return web.json_response({'workspace':core.ws_obj(core.CONN.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':core.channel_obj(core.get_channel(cid))},status=201)
@routes.get('/api/workspaces')
async def listing(request):
    rows=core.CONN.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(request['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}')
async def detail(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': core.fail(403,'forbidden')
    incp=request.query.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
    inca=request.query.get('include_archived','').lower() in ('1','true')
    rows=core.CONN.execute('select * from channels where workspace_id=? and is_dm=0 order by id',(w['id'],)).fetchall()
    out=[]
    for c in rows:
        if c['is_archived'] and not inca: continue
        if c['is_private'] and not incp and not core.is_ch_member(uid,c['id']): continue
        out.append(core.channel_obj(c))
    return web.json_response({'workspace':core.ws_obj(w),'channels':out,'read_state':[core.read_state(uid,x['id']) for x in out]})
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    w=core.get_ws(request.match_info['slug']); require_role(request['user']['id'],w['id'])
    b=core.parse_body(await request.read()); vals=[]; args=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): core.fail(400,'invalid name')
        vals.append('name=?'); args.append(b['name'])
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): core.fail(400,'invalid join_mode')
        vals.append('join_mode=?'); args.append(b['join_mode'])
    if vals:
        args.append(w['id'])
        with core.tx(): core.CONN.execute('update workspaces set '+','.join(vals)+' where id=?',args)
    return web.json_response({'workspace':core.ws_obj(core.get_ws(w['slug']))})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    w=core.get_ws(request.match_info['slug'])
    if not core.role_of(request['user']['id'],w['id']): core.fail(403,'forbidden')
    rs=core.CONN.execute('select * from members where workspace_id=? order by user_id',(w['id'],)).fetchall()
    return web.json_response({'members':[core.member_obj(x) for x in rs]})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; actor=core.role_of(uid,w['id'])
    if actor not in ('owner','admin'): core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); role=b.get('role')
    if role not in ('admin','member','guest'): core.fail(400,'invalid role')
    target=core.as_id(request.match_info['user_id']); row=core.CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
    if not row: core.fail(404,'member not found')
    if row['role']=='owner': core.fail(403,'cannot change owner')
    if actor=='admin' and row['role']=='admin' and target!=uid: core.fail(403,'forbidden')
    with core.tx(): core.CONN.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target))
    return web.json_response({'member':core.member_obj(core.CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone())})
import secrets, time
from datetime import datetime, timezone, timedelta
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if uid!=w['owner_id']: core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); target=core.as_id(b.get('new_owner_id'))
    if target is None: core.fail(400,'invalid new_owner_id')
    row=core.CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
    if not row or row['role']!='admin': core.fail(400,'target must be admin')
    with core.tx():
        core.CONN.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],uid))
        core.CONN.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target))
        core.CONN.execute('update workspaces set owner_id=? where id=?',(target,w['id']))
    return web.json_response({'workspace':core.ws_obj(core.get_ws(w['slug'])),'member':core.member_obj(core.CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone())})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if core.role_of(uid,w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    b=core.parse_body(await request.read())
    mx=b.get('max_uses')
    if mx is None: mx=1
    elif not core.is_int(mx) or mx<1: core.fail(400,'invalid max_uses')
    ex=b.get('expires_in_seconds')
    if ex is not None and not core.is_int(ex): core.fail(400,'invalid expires_in_seconds')
    iid=b.get('invited_user_id'); inu=b.get('invited_username')
    if iid is not None and core.as_id(iid) is None: core.fail(400,'invalid invited_user_id')
    if inu is not None and not isinstance(inu,str): core.fail(400,'invalid invited_username')
    byid=core.user_by_id(core.as_id(iid)) if iid is not None else None
    byname=core.CONN.execute('select * from users where username=?',(inu,)).fetchone() if inu is not None else None
    if iid is not None and not byid: core.fail(404,'user not found')
    if inu is not None and not byname: core.fail(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: core.fail(400,'different users')
    target=(byid or byname)['id'] if (byid or byname) else None
    if target is not None: mx=1
    created=core.now(); exp=None if ex is None else str(time.time()+ex)
    code=secrets.token_hex(8)
    with core.tx():
        core.CONN.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,revoked,created_at) values(?,?,?,?,?,?,?,?,?)',(code,w['id'],uid,target,mx,0,exp,0,created))
    return web.json_response({'invitation':core.invitation_obj(core.CONN.execute('select * from invitations where code=?',(code,)).fetchone())},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if core.role_of(uid,w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    rows=core.CONN.execute('select * from invitations where workspace_id=? and revoked=0 and uses<max_uses and (expires_at is null or cast(expires_at as real)>?) order by created_at',(w['id'],time.time())).fetchall()
    return web.json_response({'invitations':[core.invitation_obj(x) for x in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if core.role_of(uid,w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    row=core.CONN.execute('select * from invitations where code=? and workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
    if not row: core.fail(404,'invitation not found')
    with core.tx(): core.CONN.execute('update invitations set revoked=1 where code=?',(row['code'],))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(request):
    code=request.match_info['code']; uid=request['user']['id']
    row=core.CONN.execute('select * from invitations where code=?',(code,)).fetchone()
    if not row or row['revoked'] or row['uses']>=row['max_uses'] or (row['expires_at'] is not None and float(row['expires_at'])<=time.time()): core.fail(404,'invitation not found')
    if row['invited_user_id'] is not None and row['invited_user_id']!=uid: core.fail(403,'forbidden')
    w=core.CONN.execute('select * from workspaces where id=?',(row['workspace_id'],)).fetchone()
    existing=core.CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if existing: return web.json_response({'workspace':core.ws_obj(w),'member':core.member_obj(existing)})
    with core.tx():
        changed=core.CONN.execute('update invitations set uses=uses+1 where code=? and uses<max_uses',(code,))
        if changed.rowcount!=1: core.fail(404,'invitation not found')
        core.CONN.execute('insert or ignore into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],uid,'member',core.now()))
    m=core.CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w),'member':core.member_obj(m)})

import re
from aiohttp import web
import core
routes=web.RouteTableDef()
def admin(uid,wid): return core.role_of(uid,wid) in ('owner','admin')
@routes.post('/api/workspaces')
async def create(request):
    b=core.parse_body(await request.read()); uid=request['user']['id']
    slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): core.fail(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): core.fail(400,'invalid name')
    if mode not in ('open','invite_only'): core.fail(400,'invalid join_mode')
    try:
        with core.tx() as c:
            t=core.now(); wid=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,uid,mode,t)).lastrowid
            c.execute('INSERT INTO members VALUES(?,?,?,?)',(wid,uid,'owner',t))
            cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t)).lastrowid
            c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,uid,t))
            w=core.get_ws(slug); ch=core.get_channel(cid)
    except Exception as e:
        if 'UNIQUE constraint failed' in str(e): core.fail(409,'workspace exists')
        raise
    return web.json_response({'workspace':core.ws_obj(w),'general_channel':core.channel_obj(ch)},status=201)
@routes.get('/api/workspaces')
async def listing(request):
    rows=core.db().execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(request['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if not core.role_of(uid,w['id']): core.fail(403,'forbidden')
    rows=core.db().execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall()
    return web.json_response({'members':[core.member_obj(x) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if not admin(uid,w['id']): core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); sets=[]; vals=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): core.fail(400,'invalid name')
        sets.append('name=?'); vals.append(b['name'])
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): core.fail(400,'invalid join_mode')
        sets.append('join_mode=?'); vals.append(b['join_mode'])
    if sets:
        with core.tx() as c: c.execute('UPDATE workspaces SET '+','.join(sets)+' WHERE id=?',(*vals,w['id']))
    return web.json_response({'workspace':core.ws_obj(core.get_ws(w['slug']))})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; target=core.as_id(request.match_info['user_id'])
    if not admin(uid,w['id']): core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); role=b.get('role')
    if role not in ('admin','member','guest'): core.fail(400,'invalid role')
    row=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not row: core.fail(404,'member not found')
    if row['role']=='owner': core.fail(403,'cannot change owner')
    if core.role_of(uid,w['id'])=='admin' and row['role']=='admin' and target!=uid: core.fail(403,'cannot change another admin')
    with core.tx() as c: c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
    return web.json_response({'member':core.member_obj(core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone())})
import time,datetime,secrets
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if core.role_of(uid,w['id'])!='owner': core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); target=core.as_id(b.get('new_owner_id'))
    if target is None: core.fail(400,'invalid new_owner_id')
    row=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not row or row['role']!='admin': core.fail(400,'target must be admin')
    with core.tx() as c:
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],uid))
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
    return web.json_response({'workspace':core.ws_obj(core.get_ws(w['slug'])),'member':core.member_obj(core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone())})
def _target(b):
    iid=core.as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    if 'invited_user_id' in b and b['invited_user_id'] is not None and iid is None: core.fail(400,'invalid invited_user_id')
    un=b.get('invited_username') if b.get('invited_username') is not None else None
    if 'invited_username' in b and b['invited_username'] is not None and not isinstance(un,str): core.fail(400,'invalid invited_username')
    a=core.user_by_id(iid) if iid is not None else None
    z=core.db().execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not a: core.fail(404,'user not found')
    if un is not None and not z: core.fail(404,'user not found')
    if a and z and a['id']!=z['id']: core.fail(400,'different users')
    return (a or z)['id'] if (a or z) else None
@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if not admin(uid,w['id']): core.fail(403,'forbidden')
    b=core.parse_body(await request.read())
    mu=b.get('max_uses',1)
    if mu is None: mu=1
    if not core.is_int(mu) or mu<1: core.fail(400,'invalid max_uses')
    ex=b.get('expires_in_seconds')
    if ex is not None and not core.is_int(ex): core.fail(400,'invalid expires_in_seconds')
    target=_target(b)
    if target is not None: mu=1
    t=core.now(); exp=str(time.time()+ex) if ex is not None else None; code=secrets.token_hex(8)
    with core.tx() as c: c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?,?,?,?)',(code,w['id'],uid,target,mu,0,exp,0,t))
    return web.json_response({'invitation':core.invitation_obj(core.db().execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if not admin(uid,w['id']): core.fail(403,'forbidden')
    nowx=time.time()
    rows=core.db().execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses ORDER BY created_at',(w['id'],)).fetchall()
    rows=[r for r in rows if r['expires_at'] is None or float(r['expires_at'])>nowx]
    return web.json_response({'invitations':[core.invitation_obj(r) for r in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if not admin(uid,w['id']): core.fail(403,'forbidden')
    row=core.db().execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
    if not row: core.fail(404,'invitation not found')
    with core.tx() as c: c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(row['code'],))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(request):
    uid=request['user']['id']; code=request.match_info['code']
    row=core.db().execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    if not row or row['revoked'] or row['uses']>=row['max_uses'] or (row['expires_at'] is not None and float(row['expires_at'])<=time.time()): core.fail(404,'invitation not found')
    if row['invited_user_id'] is not None and row['invited_user_id']!=uid: core.fail(403,'invitation targeted')
    existing=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(row['workspace_id'],uid)).fetchone()
    if existing: return web.json_response({'workspace':core.ws_obj(core.db().execute('SELECT * FROM workspaces WHERE id=?',(row['workspace_id'],)).fetchone()),'member':core.member_obj(existing)})
    with core.tx() as c:
        changed=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0',(code,)).rowcount
        if not changed: core.fail(404,'invitation not found')
        c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(row['workspace_id'],uid,'member',core.now()))
    w2=core.db().execute('SELECT * FROM workspaces WHERE id=?',(row['workspace_id'],)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w2),'member':core.member_obj(core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w2['id'],uid)).fetchone())})
@routes.get('/api/workspaces/{slug}')
async def workspace_detail(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': core.fail(403,'forbidden')
    q=request.query
    incp=q.get('include_private','').lower() in ('1','true')
    inca=q.get('include_archived','').lower() in ('1','true')
    rows=core.db().execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id',(w['id'],)).fetchall()
    chans=[]
    for c in rows:
        if c['is_archived'] and not inca: continue
        if c['is_private'] and not core.is_ch_member(uid,c['id']) and not (incp and role in ('owner','admin')): continue
        chans.append(core.channel_obj(c))
    return web.json_response({'workspace':core.ws_obj(w),'channels':chans,'read_state':[core.read_state(uid,x['id']) for x in chans]})

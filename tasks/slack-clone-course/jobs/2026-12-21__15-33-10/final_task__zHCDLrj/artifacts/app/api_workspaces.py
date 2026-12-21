import re, sqlite3
from aiohttp import web
import core
routes=web.RouteTableDef()
def body(req): return core.parse_body(req._read_bytes if hasattr(req,'_read_bytes') else b'')
def member(c,wid,uid):
    r=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(wid,uid)).fetchone()
    if not r: core.fail(403,'not a workspace member')
    return r
def getws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: core.fail(404,'workspace not found')
    return r
def ment(c,r):
    u=core.user_obj(r)
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':u}
def chobj(r): return core.channel_obj(r)
@routes.post('/api/workspaces')
async def create(req):
    b=core.parse_body(await req.read()); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): core.fail(400,'invalid workspace')
    t=core.now(); uid=req['user']['id']
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,uid,jm,t)); wid=cur.lastrowid
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,uid,'owner',t))
            cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t)); cid=cur.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    except sqlite3.IntegrityError: core.fail(409,'workspace already exists')
    return web.json_response({'workspace':core.ws_obj(w),'general_channel':chobj(ch)},status=201)
@routes.get('/api/workspaces')
async def listing(req):
    c=core.db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(req['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}')
async def detail(req):
    c=core.db(); w=getws(c,req.match_info['slug'])
    role=core.role_of(c,w['id'],req['user']['id'])
    if role is None and w['join_mode']=='invite_only': core.fail(403,'forbidden')
    incarch=req.query.get('include_archived','').lower() in ('1','true')
    incpriv=req.query.get('include_private','').lower() in ('1','true') and core.role_of(c,w['id'],req['user']['id']) in ('owner','admin')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 AND (is_archived=0 OR ?) AND (is_private=0 OR ? OR EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=channels.id AND cm.user_id=?)) ORDER BY id',(w['id'],incarch,incpriv,req['user']['id'])).fetchall()
    return web.json_response({'workspace':core.ws_obj(w),'channels':[chobj(x) for x in rows],'read_state':[core.read_state(c,req['user']['id'],x['id']) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
    c=core.db(); w=getws(c,req.match_info['slug']); member(c,w['id'],req['user']['id'])
    return web.json_response({'members':[ment(c,x) for x in c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],))]})
@routes.patch('/api/workspaces/{slug}')
async def patchws(req):
    b=core.parse_body(await req.read()); c=core.db(); w=getws(c,req.match_info['slug']); r=member(c,w['id'],req['user']['id'])
    if r['role'] not in ('owner','admin'): core.fail(403,'forbidden')
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): core.fail(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): core.fail(400,'invalid join_mode')
    with core.tx() as x:
        if 'name' in b:x.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
        if 'join_mode' in b:x.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
        w=x.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patchmember(req):
    b=core.parse_body(await req.read()); uid=core.as_id(req.match_info['user_id']); c=core.db(); w=getws(c,req.match_info['slug']); actor=member(c,w['id'],req['user']['id'])
    if actor['role'] not in ('owner','admin'): core.fail(403,'forbidden')
    role=b.get('role')
    if role not in ('admin','member','guest'): core.fail(400,'invalid role')
    target=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    if not target: core.fail(404,'member not found')
    if target['role']=='owner': core.fail(403,'forbidden')
    if actor['role']=='admin' and target['role']=='admin' and uid!=req['user']['id']: core.fail(403,'forbidden')
    if target['role']=='owner': core.fail(403,'cannot modify owner')
    with core.tx() as x:x.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],uid))
    target=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    return web.json_response({'member':ment(c,target)})
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
    b=core.parse_body(await req.read()); c=core.db(); w=getws(c,req.match_info['slug']); r=member(c,w['id'],req['user']['id'])
    name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if topic is None: topic=''
    if r['role']=='guest' or (private is True and r['role'] not in ('owner','admin')): core.fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: core.fail(400,'invalid channel')
    try:
        with core.tx() as x:
            cur=x.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,req['user']['id'],core.now())); cid=cur.lastrowid
            x.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],core.now()))
            ch=x.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    except sqlite3.IntegrityError: core.fail(409,'channel already exists')
    return web.json_response({'channel':chobj(ch)},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    c=core.db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: core.fail(404,'channel not found')
    core.not_archived(ch)
    uid=req['user']['id']; w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    existing=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
    if ch['is_private']:
        if existing: return web.json_response({'channel':chobj(ch)})
        core.fail(403,'forbidden')
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not r:
        if w['join_mode']!='open': core.fail(403,'forbidden')
        with core.tx() as x:
            x.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
    elif r['role']=='guest': core.fail(403,'forbidden')
    inserted=not existing
    with core.tx() as x:
        x.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,core.now()))
        if inserted:
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
            core.emit(x,ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(u)})
    return web.json_response({'channel':chobj(ch)})
import time, secrets
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    b=core.parse_body(await req.read()); c=core.db(); w=getws(c,req.match_info['slug']); actor=member(c,w['id'],req['user']['id'])
    if actor['role']!='owner': core.fail(403,'forbidden')
    uid=core.as_id(b.get('new_owner_id'))
    target=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone() if uid is not None else None
    if not target or target['role']!='admin': core.fail(400,'target must be admin')
    with core.tx() as x:
        x.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],req['user']['id']))
        x.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],uid))
        x.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(uid,w['id']))
        nw=x.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
        nm=x.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    return web.json_response({'workspace':core.ws_obj(nw),'member':ment(c,nm)})
def inv_target(c,b):
    iid=core.as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    un=b.get('invited_username') if b.get('invited_username') is not None else None
    if b.get('invited_user_id') is not None and iid is None: core.fail(400,'invalid invited_user_id')
    if b.get('invited_username') is not None and not isinstance(un,str): core.fail(400,'invalid invited_username')
    ui=c.execute('SELECT * FROM users WHERE id=?',(iid,)).fetchone() if iid is not None else None
    uu=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not ui: core.fail(404,'user not found')
    if un is not None and not uu: core.fail(404,'user not found')
    if ui and uu and ui['id']!=uu['id']: core.fail(400,'different users')
    return (ui or uu)['id'] if (ui or uu) else None
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    b=core.parse_body(await req.read()); c=core.db(); w=getws(c,req.match_info['slug']); a=member(c,w['id'],req['user']['id'])
    if a['role'] not in ('owner','admin'): core.fail(403,'forbidden')
    for k in ('max_uses','expires_in_seconds'):
        if k in b and b[k] is not None and (not core.is_int(b[k]) or (k=='max_uses' and b[k]<1)): core.fail(400,'invalid invitation')
    target=inv_target(c,b)
    mx=b.get('max_uses') or 1
    if target is not None: mx=1
    created=core.now(); secs=b.get('expires_in_seconds')
    exp=str(time.time()+secs) if secs is not None else None
    code=secrets.token_hex(8)
    with core.tx() as x:
        x.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],target,mx,0,exp,created))
        row=x.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return web.json_response({'invitation':core.invitation_obj(row)},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    c=core.db(); w=getws(c,req.match_info['slug']); a=member(c,w['id'],req['user']['id'])
    if a['role'] not in ('owner','admin'): core.fail(403,'forbidden')
    nowt=time.time()
    rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?) ORDER BY created_at',(w['id'],nowt))
    return web.json_response({'invitations':[core.invitation_obj(x) for x in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(req):
    c=core.db(); w=getws(c,req.match_info['slug']); a=member(c,w['id'],req['user']['id'])
    if a['role'] not in ('owner','admin'): core.fail(403,'forbidden')
    found=c.execute('SELECT 1 FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not found: core.fail(404,'invitation not found')
    with core.tx() as x:
        x.execute('UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id']))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(req):
    c=core.db(); code=req.match_info['code']; uid=req['user']['id']; nowt=time.time()
    row=c.execute('SELECT * FROM invitations WHERE code=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?)',(code,nowt)).fetchone()
    if not row: core.fail(404,'invitation not found')
    if row['invited_user_id'] is not None and row['invited_user_id']!=uid: core.fail(403,'invitation is targeted')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(row['workspace_id'],)).fetchone()
    existing=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    if existing: return web.json_response({'workspace':core.ws_obj(w),'member':ment(c,existing)})
    with core.tx() as x:
        changed=x.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0 AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?)',(code,nowt)).rowcount
        if not changed: core.fail(404,'invitation not found')
        x.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
        m=x.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w),'member':ment(c,m)})

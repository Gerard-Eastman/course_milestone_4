from aiohttp import web
import re, core
routes=web.RouteTableDef()
def body(req): return core.parse_body(req._read_bytes if hasattr(req,'_read_bytes') else b'')
def member_obj(r):
    u=core.db().execute('SELECT * FROM users WHERE id=?',(r['user_id'],)).fetchone()
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':core.user_obj(u)}
def getws(slug):
    r=core.db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: core.fail(404,'workspace not found')
    return r
def admin(uid,wid):
    role=core.role_of(uid,wid)
    if role not in ('owner','admin'): core.fail(403,'forbidden')
    return role
@routes.post('/api/workspaces')
async def create(req):
    b=core.parse_body(await req.read()); slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or mode not in ('open','invite_only'): core.fail(400,'invalid workspace')
    uid=req['user']['id']; t=core.now()
    with core.tx() as c:
        try:
            c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,uid,mode,t))
        except Exception: raise
        wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,uid,'owner',t))
        c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t))
        cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w),'general_channel':core.channel_obj(ch)},status=201)
@routes.get('/api/workspaces')
async def listing(req):
    rows=core.db().execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(req['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
    w=getws(req.match_info['slug'])
    if not core.role_of(req['user']['id'],w['id']): core.fail(403,'forbidden')
    rows=core.db().execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall()
    return web.json_response({'members':[member_obj(x) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch(req):
    w=getws(req.match_info['slug']); admin(req['user']['id'],w['id']); b=core.parse_body(await req.read())
    vals=[]; args=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): core.fail(400,'invalid name')
        vals.append('name=?'); args.append(b['name'])
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): core.fail(400,'invalid join_mode')
        vals.append('join_mode=?'); args.append(b['join_mode'])
    if vals:
        with core.tx() as c: c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']])
    w=core.db().execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id:[0-9]+}')
async def patch_member(req):
    w=getws(req.match_info['slug']); caller=admin(req['user']['id'],w['id']); target=core.as_id(req.match_info['user_id'])
    b=core.parse_body(await req.read()); role=b.get('role')
    if role not in ('admin','member','guest'): core.fail(400,'invalid role')
    m=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not m: core.fail(404,'member not found')
    if m['role']=='owner' or target==w['owner_id']: core.fail(403,'forbidden')
    if caller=='admin' and m['role']=='admin' and target!=req['user']['id']: core.fail(403,'forbidden')
    with core.tx() as c: c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
    m=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'member':member_obj(m)})
import secrets,time
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    w=getws(req.match_info['slug'])
    if core.role_of(req['user']['id'],w['id'])!='owner': core.fail(403,'forbidden')
    b=core.parse_body(await req.read()); target=core.as_id(b.get('new_owner_id'))
    if target is None: core.fail(400,'invalid new owner')
    m=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not m or m['role']!='admin': core.fail(400,'target must be admin')
    with core.tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],req['user']['id']))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
        nw=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
        nm=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'workspace':core.ws_obj(nw),'member':member_obj(nm)})
def active_inv(r):
    return not r['revoked'] and int(r['uses'])<int(r['max_uses']) and (r['expires_at'] is None or float(r['expires_at'])>time.time())
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    w=getws(req.match_info['slug'])
    if core.role_of(req['user']['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    b=core.parse_body(await req.read()); mi=b.get('max_uses'); ei=b.get('expires_in_seconds')
    if mi is not None and (not core.is_int(mi) or mi<1): core.fail(400,'invalid max_uses')
    if ei is not None and not core.is_int(ei): core.fail(400,'invalid expiry')
    iid=core.as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    if b.get('invited_user_id') is not None and iid is None: core.fail(400,'invalid invited user')
    un=b.get('invited_username')
    if un is not None and not isinstance(un,str): core.fail(400,'invalid invited username')
    byid=core.db().execute('SELECT * FROM users WHERE id=?',(iid,)).fetchone() if iid is not None else None
    byname=core.db().execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if (iid is not None and not byid) or (un is not None and not byname): core.fail(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: core.fail(400,'different users')
    target=(byid or byname)
    code=secrets.token_hex(8); created=core.now(); exp=None if ei is None else str(time.time()+ei)
    with core.tx() as c:
        c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',
                  (code,w['id'],req['user']['id'],target['id'] if target else None,1 if target else (mi or 1),0,exp,created))
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return web.json_response({'invitation':core.invitation_obj(r)},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    w=getws(req.match_info['slug'])
    if core.role_of(req['user']['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    rows=core.db().execute('SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at',(w['id'],)).fetchall()
    rows=[r for r in rows if active_inv(r)]
    return web.json_response({'invitations':[core.invitation_obj(r) for r in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(req):
    w=getws(req.match_info['slug'])
    if core.role_of(req['user']['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
    r=core.db().execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: core.fail(404,'invitation not found')
    with core.tx() as c: c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(req):
    r=core.db().execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    if not r or not active_inv(r): core.fail(404,'invitation not found')
    uid=req['user']['id']
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid: core.fail(403,'forbidden')
    existing=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
    if existing: return web.json_response({'workspace':core.ws_obj(core.db().execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()),'member':member_obj(existing)})
    with core.tx() as c:
        cur=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0 AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?)',(r['code'],time.time()))
        if cur.rowcount!=1: core.fail(404,'invitation not found')
        c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(r['workspace_id'],uid,'member',core.now()))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w),'member':member_obj(m)})
@routes.get('/api/workspaces/{slug}')
async def workspace_detail(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']; role=core.role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': core.fail(403,'forbidden')
    incp=req.query.get('include_private','').lower() in ('1','true')
    inca=req.query.get('include_archived','').lower() in ('1','true')
    rows=core.db().execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for c in rows:
        if c['is_dm'] or (c['is_archived'] and not inca): continue
        if c['is_private'] and not core.is_ch_member(uid,c['id']) and not (incp and role in ('owner','admin')): continue
        if not c['is_private'] and not role and c['is_archived']: continue
        out.append(core.channel_obj(c))
    return web.json_response({'workspace':core.ws_obj(w),'channels':out,'read_state':[core.read_state(uid,c['id']) for c in out]})

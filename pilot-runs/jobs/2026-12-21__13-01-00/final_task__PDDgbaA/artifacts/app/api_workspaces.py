import re
from aiohttp import web
import core
routes=web.RouteTableDef()
def bodyerr(msg,status=400): raise core.APIError(status,msg)
def require_role(uid,wid,roles=('owner','admin')):
    role=core.role_of(uid,wid)
    if role not in roles: bodyerr('forbidden',403)
    return role
@routes.post('/api/workspaces')
async def create_workspace(request):
    b=await core.parse_body(request); uid=request['user']['id']
    slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): bodyerr('invalid slug')
    if not isinstance(name,str) or not name.strip(): bodyerr('invalid name')
    if mode not in ('open','invite_only'): bodyerr('invalid join_mode')
    with core.tx() as c:
        try:
            w=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,uid,mode,core.now()))
            wid=w.lastrowid; c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,uid,'owner',core.now()))
            ch=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,core.now()))
            cid=ch.lastrowid; c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,core.now()))
        except Exception as e:
            if 'UNIQUE' in str(e): bodyerr('slug already exists',409)
            raise
        wr=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); cr=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return web.json_response({'workspace':core.ws_obj(wr),'general_channel':core.channel_obj(cr)},status=201)
@routes.get('/api/workspaces')
async def list_workspaces(request):
    rows=core.db().execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(request['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}')
async def detail(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': bodyerr('forbidden',403)
    inca=request.query.get('include_archived','').lower() in ('1','true')
    incp=request.query.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
    sql='SELECT * FROM channels WHERE workspace_id=? AND is_dm=0'
    args=[w['id']]
    if not incp: sql+=' AND (is_private=0 OR id IN (SELECT channel_id FROM channel_members WHERE user_id=?))'; args.append(uid)
    if not inca: sql+=' AND is_archived=0'
    rows=core.db().execute(sql+' ORDER BY id',args).fetchall()
    return web.json_response({'workspace':core.ws_obj(w),'channels':[core.channel_obj(x) for x in rows],'read_state':[core.read_state(uid,x['id']) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch_workspace(request):
    w=core.get_ws(request.match_info['slug']); require_role(request['user']['id'],w['id'])
    b=await core.parse_body(request); vals={}
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): bodyerr('invalid name')
        vals['name']=b['name']
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): bodyerr('invalid join_mode')
        vals['join_mode']=b['join_mode']
    with core.tx() as c:
        if vals: c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(w['id'],))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w)})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    w=core.get_ws(request.match_info['slug'])
    if not core.role_of(request['user']['id'],w['id']): bodyerr('forbidden',403)
    rows=core.db().execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall()
    return web.json_response({'members':[core.member_obj(x) for x in rows]})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; caller=core.role_of(uid,w['id'])
    if caller not in ('owner','admin'): bodyerr('forbidden',403)
    b=await core.parse_body(request); role=b.get('role')
    if role not in ('admin','member','guest'): bodyerr('invalid role')
    target=core.as_id(request.match_info['user_id']); row=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not row: bodyerr('user not found',404)
    if row['role']=='owner' or (caller=='admin' and row['role']=='admin' and target!=uid): bodyerr('forbidden',403)
    with core.tx() as c:
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
        row=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'member':core.member_obj(row)})
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
    if role not in ('owner','admin','member'): bodyerr('forbidden',403)
    b=await core.parse_body(request); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if topic is None: topic=''
    if private is True and role not in ('owner','admin'): bodyerr('forbidden',403)
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): bodyerr('invalid channel name')
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: bodyerr('invalid channel')
    try:
        with core.tx() as c:
            x=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,uid,core.now()))
            cid=x.lastrowid; c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,core.now()))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    except Exception as e:
        if 'UNIQUE' in str(e): bodyerr('channel exists',409)
        raise
    return web.json_response({'channel':core.channel_obj(ch)},status=201)

import time, secrets, datetime
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer_ownership(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if uid!=w['owner_id']: bodyerr('forbidden',403)
    b=await core.parse_body(request); target=core.as_id(b.get('new_owner_id'))
    if target is None: bodyerr('invalid owner')
    row=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not row or row['role']!='admin': bodyerr('invalid owner')
    with core.tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
        nw=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
        nm=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'workspace':core.ws_obj(nw),'member':core.member_obj(nm)})
def active_inv(r):
    return not r['revoked'] and r['uses']<r['max_uses'] and (r['expires_at'] is None or datetime.datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp()>time.time())
@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    require_role(uid,w['id'])
    b=await core.parse_body(request)
    def present(k): return k in b and b[k] is not None
    mx=b.get('max_uses',1)
    if mx is None: mx=1
    if present('max_uses') and (not isinstance(mx,int) or isinstance(mx,bool) or mx<1): bodyerr('invalid max_uses')
    exp=b.get('expires_in_seconds')
    if present('expires_in_seconds') and (not isinstance(exp,int) or isinstance(exp,bool)): bodyerr('invalid expiry')
    iid=b.get('invited_user_id'); iun=b.get('invited_username')
    if present('invited_user_id') and core.as_id(iid) is None: bodyerr('invalid invited user')
    if present('invited_username') and not isinstance(iun,str): bodyerr('invalid invited username')
    byid=core.as_id(iid) if present('invited_user_id') else None
    if present('invited_user_id') and present('invited_username'):
        uu=core.db().execute('SELECT id FROM users WHERE username=?',(iun,)).fetchone()
        if uu and uu['id']!=byid: bodyerr('different users')
    if byid is not None: target=core.db().execute('SELECT * FROM users WHERE id=?',(byid,)).fetchone()
    elif present('invited_username'): target=core.db().execute('SELECT * FROM users WHERE username=?',(iun,)).fetchone()
    else: target=None
    if (present('invited_user_id') or present('invited_username')) and not target: bodyerr('unknown user',404)
    if target: byid=target['id']; mx=1
    created=core.now(); expires=None
    if present('expires_in_seconds'):
        expires=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=exp)).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8)
    with core.tx() as c:
        c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],uid,byid,mx,0,expires,created))
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return web.json_response({'invitation':core.invitation_obj(r)},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(request):
    w=core.get_ws(request.match_info['slug']); require_role(request['user']['id'],w['id'])
    rows=core.db().execute('SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at',(w['id'],)).fetchall()
    return web.json_response({'invitations':[core.invitation_obj(x) for x in rows if active_inv(x)]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(request):
    w=core.get_ws(request.match_info['slug']); require_role(request['user']['id'],w['id'])
    with core.tx() as c:
        r=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
        if not r: bodyerr('not found',404)
        c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(request):
    uid=request['user']['id']; code=request.match_info['code']
    with core.tx() as c:
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
        if not r or not active_inv(r): bodyerr('not found',404)
        if r['invited_user_id'] is not None and r['invited_user_id']!=uid: bodyerr('forbidden',403)
        existing=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
        if existing:
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
            return web.json_response({'workspace':core.ws_obj(w),'member':core.member_obj(existing)})
        changed=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0',(code,)).rowcount
        if not changed: bodyerr('not found',404)
        c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(r['workspace_id'],uid,'member',core.now()))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
        m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
    return web.json_response({'workspace':core.ws_obj(w),'member':core.member_obj(m)})

import re
from aiohttp import web
from core import db, tx, fail, parse_body, now, as_id, user_obj, ws_obj, channel_obj, role_of, emit
routes=web.RouteTableDef()
def ws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def member(c,w,u):
    r=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone()
    if not r: fail(403,'forbidden')
    return r
def mobj(c,r):
    u=c.execute('SELECT * FROM users WHERE id=?',(r['user_id'],)).fetchone()
    x=user_obj(u)
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':x}
@routes.post('/api/workspaces')
async def create(request):
    b=await parse_body(request); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode','open')
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): fail(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): fail(400,'invalid name')
    if jm is None: jm='open'
    if jm not in ('open','invite_only'): fail(400,'invalid join_mode')
    c=db()
    try:
        with tx(c):
            try: wid=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,request['user']['id'],jm,now())).lastrowid
            except Exception as e:
                if 'UNIQUE' in str(e): fail(409,'workspace exists')
                raise
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,request['user']['id'],'owner',now()))
            cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,request['user']['id'],now())).lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,request['user']['id'],now()))
        return web.json_response({'workspace':ws_obj(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},status=201)
    finally: c.close()
@routes.get('/api/workspaces')
async def listing(request):
    c=db()
    try:
        rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(request['user']['id'],)).fetchall()
        return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
    finally:c.close()
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    c=db()
    try:
        w=ws(c,request.match_info['slug']); member(c,w['id'],request['user']['id'])
        return web.json_response({'members':[mobj(c,x) for x in c.execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall()]})
    finally:c.close()
@routes.patch('/api/workspaces/{slug}')
async def patch_ws(request):
    b=await parse_body(request); c=db()
    try:
        w=ws(c,request.match_info['slug']); r=member(c,w['id'],request['user']['id'])
        if r['role'] not in ('owner','admin'): fail(403,'forbidden')
        vals=[]
        if 'name' in b:
            if not isinstance(b['name'],str) or not b['name'].strip(): fail(400,'invalid name')
            vals.append(('name',b['name']))
        if 'join_mode' in b:
            if b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join_mode')
            vals.append(('join_mode',b['join_mode']))
        with tx(c):
            for k,v in vals:c.execute(f'UPDATE workspaces SET {k}=? WHERE id=?',(v,w['id']))
        return web.json_response({'workspace':ws_obj(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
    finally:c.close()
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(request):
    b=await parse_body(request); role=b.get('role'); tid=as_id(request.match_info['user_id']); c=db()
    try:
        w=ws(c,request.match_info['slug']); caller=member(c,w['id'],request['user']['id'])
        if caller['role'] not in ('owner','admin'): fail(403,'forbidden')
        if role not in ('admin','member','guest'): fail(400,'invalid role')
        target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone()
        if not target: fail(404,'member not found')
        if target['role']=='owner': fail(403,'forbidden')
        if caller['role']=='admin' and target['role']=='admin' and tid!=request['user']['id']: fail(403,'forbidden')
        with tx(c): c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],tid))
        return web.json_response({'member':mobj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone())})
    finally:c.close()
import secrets, time
def inv_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':(now() if False else None) if not r['expires_at'] else __import__('datetime').datetime.fromtimestamp(float(r['expires_at']),__import__('datetime').timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.')+f"{int((float(r['expires_at'])%1)*1000):03d}Z",'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    b=await parse_body(request); nid=as_id(b.get('new_owner_id')); c=db()
    try:
        w=ws(c,request.match_info['slug']); cur=member(c,w['id'],request['user']['id'])
        if cur['role']!='owner': fail(403,'forbidden')
        t=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],nid)).fetchone()
        if not t or t['role']!='admin': fail(400,'target must be admin')
        with tx(c):
            c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],request['user']['id']))
            c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],nid))
            c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(nid,w['id']))
        return web.json_response({'workspace':ws_obj(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()),'member':mobj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],nid)).fetchone())})
    finally:c.close()
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(request):
    b=await parse_body(request); c=db()
    try:
        w=ws(c,request.match_info['slug']); r=member(c,w['id'],request['user']['id'])
        if r['role'] not in ('owner','admin'): fail(403,'forbidden')
        mi=b.get('max_uses'); ex=b.get('expires_in_seconds'); iid=b.get('invited_user_id'); un=b.get('invited_username')
        if mi is not None and (not isinstance(mi,int) or isinstance(mi,bool) or mi<1): fail(400,'invalid max_uses')
        if ex is not None and (not isinstance(ex,int) or isinstance(ex,bool)): fail(400,'invalid expiration')
        if iid is not None and as_id(iid) is None: fail(400,'invalid user id')
        if un is not None and not isinstance(un,str): fail(400,'invalid username')
        target=None
        if iid is not None: target=c.execute('SELECT * FROM users WHERE id=?',(as_id(iid),)).fetchone()
        if un is not None:
            by=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
            if target and by and target['id']!=by['id']: fail(400,'different users')
            target=target or by
        if (iid is not None or un is not None) and not target: fail(404,'user not found')
        code=secrets.token_hex(8); created=time.time(); exp=None if ex is None else str(created+ex); maxu=1 if target else (mi or 1)
        with tx(c): c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],request['user']['id'],target['id'] if target else None,maxu,0,exp,now()))
        return web.json_response({'invitation':inv_obj(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},status=201)
    finally:c.close()
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(request):
    c=db()
    try:
        w=ws(c,request.match_info['slug']); r=member(c,w['id'],request['user']['id'])
        if r['role'] not in ('owner','admin'): fail(403,'forbidden')
        ts=time.time(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?) ORDER BY created_at',(w['id'],ts)).fetchall()
        return web.json_response({'invitations':[inv_obj(x) for x in rows]})
    finally:c.close()
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(request):
    c=db()
    try:
        w=ws(c,request.match_info['slug']); r=member(c,w['id'],request['user']['id'])
        if r['role'] not in ('owner','admin'): fail(403,'forbidden')
        x=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
        if x:
            with tx(c): c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(x['code'],))
        else: fail(404,'invitation not found')
        return web.json_response({'deleted':True})
    finally:c.close()
@routes.post('/api/invitations/{code}/accept')
async def accept(request):
    c=db()
    try:
        x=c.execute('SELECT * FROM invitations WHERE code=?',(request.match_info['code'],)).fetchone()
        if not x or x['revoked'] or x['uses']>=x['max_uses'] or (x['expires_at'] and time.time()>=float(x['expires_at'])): fail(404,'invitation not found')
        uid=request['user']['id']; existing=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(x['workspace_id'],uid)).fetchone()
        if x['invited_user_id'] is not None and x['invited_user_id']!=uid: fail(403,'invitation targeted')
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
        if existing: return web.json_response({'workspace':ws_obj(w),'member':mobj(c,existing)})
        with tx(c):
            changed=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(x['code'],)).rowcount
            if not changed: fail(404,'invitation not found')
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(x['workspace_id'],uid,'member',now()))
        return web.json_response({'workspace':ws_obj(w),'member':mobj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(x['workspace_id'],uid)).fetchone())})
    finally:c.close()
@routes.get('/api/workspaces/{slug}')
async def workspace_detail(request):
    c=db()
    try:
        w=ws(c,request.match_info['slug']); u=request['user']['id']; r=role_of(c,w['id'],u)
        if not r and w['join_mode']=='invite_only': fail(403,'forbidden')
        incp=request.query.get('include_private','').lower() in ('1','true')
        inca=request.query.get('include_archived','').lower() in ('1','true')
        rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id',(w['id'],)).fetchall()
        out=[]
        for x in rows:
            if x['is_archived'] and not inca: continue
            if x['is_private'] and not (r in ('owner','admin') and incp) and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u)).fetchone(): continue
            out.append(__import__('core').channel_obj(x))
        return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[__import__('api_channels').rs(c,u,x['id']) for x in rows if (not x['is_archived'] or inca) and (not x['is_private'] or r in ('owner','admin') and incp or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u)).fetchone())]})
    finally:c.close()

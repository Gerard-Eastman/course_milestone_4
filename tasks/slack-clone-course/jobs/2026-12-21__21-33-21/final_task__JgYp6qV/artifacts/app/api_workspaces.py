import re,secrets,time
from aiohttp import web
from core import *
routes=web.RouteTableDef()
def actor(req): return req['user']['id']
def admin(c,wid,uid):
    r=role_of(c,wid,uid)
    if r not in ('owner','admin'): fail(403,'forbidden')
    return r
@routes.post('/api/workspaces')
async def create(req):
    b=await parse_body(req); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
    c=db(); uid=actor(req)
    try:
        with tx(c):
            t=now(); x=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,uid,jm,t)); wid=x.lastrowid
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,uid,'owner',t))
            x=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t)); cid=x.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
        return web.json_response({'workspace':ws_obj(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'workspace exists')
        raise
    finally: c.close()
@routes.get('/api/workspaces')
async def listing(req):
    c=db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(actor(req),)).fetchall(); c.close()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}')
async def detail(req):
    c=db(); w=get_ws(c,req.match_info['slug']); uid=actor(req); role=role_of(c,w['id'],uid)
    if not role and w['join_mode']=='invite_only': c.close(); fail(403,'forbidden')
    incp=req.query.get('include_private','').lower() in ('1','true'); inca=req.query.get('include_archived','').lower() in ('1','true')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall(); out=[]
    for x in rows:
        if x['is_archived'] and not inca: continue
        if x['is_dm']: continue
        if x['is_private'] and not is_ch_member(c,x['id'],uid) and not (incp and role in ('owner','admin')): continue
        if not x['is_private'] and not role and x['is_archived']: continue
        out.append(channel_obj(x))
    states=[read_state(c,uid,x['id']) for x in rows if (not x['is_archived'] or inca) and not x['is_dm'] and (not x['is_private'] or is_ch_member(c,x['id'],uid) or (incp and role in ('owner','admin')))]
    c.close(); return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':states})
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if not role_of(c,w['id'],actor(req)): c.close(); fail(403,'forbidden')
    rows=c.execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall(); out=[member_obj(c,x) for x in rows]; c.close()
    return web.json_response({'members':out})
@routes.patch('/api/workspaces/{slug}')
async def patch(req):
    c=db(); w=get_ws(c,req.match_info['slug']); admin(c,w['id'],actor(req)); b=await parse_body(req)
    vals=[]; args=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): c.close(); fail(400,'invalid name')
        vals.append('name=?'); args.append(b['name'])
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): c.close(); fail(400,'invalid join mode')
        vals.append('join_mode=?'); args.append(b['join_mode'])
    if vals:
        with tx(c): c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']])
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    c.close(); return web.json_response({'workspace':ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(req):
    c=db(); w=get_ws(c,req.match_info['slug']); my=role_of(c,w['id'],actor(req))
    if my not in ('owner','admin'): c.close(); fail(403,'forbidden')
    tid=as_id(req.match_info['user_id'])
    if tid is None: c.close(); fail(404,'unknown member')
    b=await parse_body(req); role=b.get('role')
    if role not in ('admin','member','guest'): c.close(); fail(400,'invalid role')
    target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone()
    if not target: c.close(); fail(404,'unknown member')
    if target['role']=='owner': c.close(); fail(403,'cannot change owner')
    if my=='admin' and target['role']=='admin' and tid!=actor(req): c.close(); fail(403,'cannot change admin')
    with tx(c): c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],tid))
    out=member_obj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone()); c.close(); return web.json_response({'member':out})
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    c=db(); w=get_ws(c,req.match_info['slug']); uid=actor(req)
    if role_of(c,w['id'],uid)!='owner': c.close(); fail(403,'forbidden')
    b=await parse_body(req); tid=as_id(b.get('new_owner_id'))
    if tid is None: c.close(); fail(400,'invalid owner')
    target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone()
    if not target or target['role']!='admin': c.close(); fail(400,'target must be admin')
    with tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],tid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(tid,w['id']))
    nw=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); nm=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone(); out=member_obj(c,nm); c.close()
    return web.json_response({'workspace':ws_obj(nw),'member':out})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    c=db(); w=get_ws(c,req.match_info['slug']); uid=actor(req)
    if role_of(c,w['id'],uid) not in ('owner','admin'): c.close(); fail(403,'forbidden')
    b=await parse_body(req)
    def optional(k): return b.get(k) if k in b and b[k] is not None else None
    mx=optional('max_uses'); ex=optional('expires_in_seconds'); iid=optional('invited_user_id'); un=optional('invited_username')
    if mx is not None and (not is_int(mx) or mx<1): c.close(); fail(400,'invalid max_uses')
    if ex is not None and not is_int(ex): c.close(); fail(400,'invalid expiry')
    if iid is not None and as_id(iid) is None: c.close(); fail(400,'invalid invited user')
    if un is not None and not isinstance(un,str): c.close(); fail(400,'invalid invited username')
    if mx is None: mx=1
    u1=None
    if iid is not None:
        u1=c.execute('SELECT * FROM users WHERE id=?',(as_id(iid),)).fetchone()
        if not u1: c.close(); fail(404,'unknown user')
    u2=None
    if un is not None:
        u2=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
        if not u2: c.close(); fail(404,'unknown user')
    if u1 and u2 and u1['id']!=u2['id']: c.close(); fail(400,'different users')
    target=(u1 or u2); iid=target['id'] if target else None
    if target: mx=1
    created=now(); expires=None
    if ex is not None: expires=__import__('datetime').datetime.fromtimestamp(time.time()+ex,__import__('datetime').timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8)
    with tx(c): c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,revoked,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(code,w['id'],uid,iid,mx,0,expires,0,created))
    r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone(); o=invitation_obj(r); c.close()
    return web.json_response({'invitation':o},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],actor(req)) not in ('owner','admin'): c.close(); fail(403,'forbidden')
    import time
    rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses',(w['id'],)).fetchall(); rows=[x for x in rows if x['expires_at'] is None or __import__('datetime').datetime.fromisoformat(x['expires_at'].replace('Z','+00:00')).timestamp()>time.time()]
    out=[invitation_obj(x) for x in rows]; c.close(); return web.json_response({'invitations':out})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],actor(req)) not in ('owner','admin'): c.close(); fail(403,'forbidden')
    r=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: c.close(); fail(404,'unknown invitation')
    with tx(c): c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    c.close(); return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(req):
    c=db(); r=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    import time
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and __import__('datetime').datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp()<=time.time()): c.close(); fail(404,'unknown invitation')
    uid=actor(req)
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid: c.close(); fail(403,'invitation targeted')
    existing=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
    if existing:
        w0=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); out={'workspace':ws_obj(w0),'member':member_obj(c,existing)}; c.close(); return web.json_response(out)
    with tx(c):
        q=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(r['code'],))
        if q.rowcount!=1: fail(404,'unknown invitation')
        c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(r['workspace_id'],uid,'member',now()))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone(); o={'workspace':ws_obj(w),'member':member_obj(c,m)}; c.close(); return web.json_response(o)

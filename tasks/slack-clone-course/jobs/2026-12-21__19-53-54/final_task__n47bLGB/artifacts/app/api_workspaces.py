import re
from aiohttp import web
from core import *
routes=web.RouteTableDef()
def get_ws(slug):
    r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def member_entry(r):
    u=user_by_id(r['user_id']); o=user_obj(u)
    return {'user_id':r['user_id'],'role':r['role'],'username':o['username'],'display_name':o['display_name'],'user':o}
@routes.post('/api/workspaces')
async def create(request):
    b=await parse_body(request); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
    u=request['user']
    try:
        with tx() as c:
            t=now(); cur=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,u['id'],jm,t)); wid=cur.lastrowid
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,u['id'],'owner',t))
            cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,'general',0,0,'',0,u['id'],t)); cid=cur.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,u['id'],t))
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'duplicate slug')
        raise
    return web.json_response({'workspace':ws_obj(db().execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':channel_obj(db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},status=201)
@routes.get('/api/workspaces')
async def listing(request):
    rows=db().execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(request['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    w=get_ws(request.match_info['slug'])
    if not role_of(request['user']['id'],w['id']):fail(403,'not member')
    rows=db().execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],))
    return web.json_response({'members':[member_entry(x) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    w=get_ws(request.match_info['slug']); role=role_of(request['user']['id'],w['id'])
    if role not in ('owner','admin'):fail(403,'forbidden')
    b=await parse_body(request)
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):fail(400,'invalid join_mode')
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()):fail(400,'invalid name')
    vals=[]; args=[]
    for k in ('name','join_mode'):
        if k in b: vals.append(k+'=?');args.append(b[k])
    if vals:
        with tx() as c:c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']])
    return web.json_response({'workspace':ws_obj(db().execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(request):
    w=get_ws(request.match_info['slug']); role=role_of(request['user']['id'],w['id'])
    if role not in ('owner','admin'):fail(403,'forbidden')
    uid=as_id(request.match_info['user_id'])
    b=await parse_body(request)
    if 'role' not in b or b.get('role') not in ('admin','member','guest'):fail(400,'invalid role')
    target=db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not target:fail(404,'member not found')
    if target['role']=='owner':fail(403,'forbidden')
    if role=='admin' and target['role']=='admin' and uid != request['user']['id']:fail(403,'forbidden')
    with tx() as c:c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(b['role'],w['id'],uid))
    return web.json_response({'member':member_entry(db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone())})
import time
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    w=get_ws(request.match_info['slug'])
    if role_of(request['user']['id'],w['id'])!='owner':fail(403,'forbidden')
    b=await parse_body(request); uid=as_id(b.get('new_owner_id'))
    if uid is None:fail(400,'invalid owner')
    t=db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not t or t['role']!='admin':fail(400,'target must be admin')
    with tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],request['user']['id']))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],uid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(uid,w['id']))
    nw=db().execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return web.json_response({'workspace':ws_obj(nw),'member':member_obj(db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone())})
def active_inv(r):
    return not r['revoked'] and r['uses']<r['max_uses'] and (r['expires_at'] is None or time.time()<__import__('datetime').datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp())
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(request):
    w=get_ws(request.match_info['slug']); role=role_of(request['user']['id'],w['id'])
    if role not in ('owner','admin'):fail(403,'forbidden')
    b=await parse_body(request); mi=b.get('max_uses'); ex=b.get('expires_in_seconds'); iid=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None; un=b.get('invited_username')
    if mi is not None and (not is_int(mi) or mi<1):fail(400,'invalid max_uses')
    if ex is not None and not is_int(ex):fail(400,'invalid expiration')
    if b.get('invited_user_id') is not None and iid is None or un is not None and not isinstance(un,str):fail(400,'invalid target')
    byid=user_by_id(iid) if iid is not None else None; byname=db().execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if isinstance(un,str) else None
    if (iid is not None and not byid) or (un is not None and not byname):fail(404,'target not found')
    if byid and byname and byid['id']!=byname['id']:fail(400,'targets differ')
    iid=(byid or byname)['id'] if (byid or byname) else None
    if iid is not None:mi=1
    code=secrets.token_hex(8); t=now(); exp=None if ex is None else __import__('datetime').datetime.fromtimestamp(time.time()+ex,__import__('datetime').timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    with tx() as c:c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,revoked,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(code,w['id'],request['user']['id'],iid,mi or 1,0,exp,0,t))
    return web.json_response({'invitation':invitation_obj(db().execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(request):
    w=get_ws(request.match_info['slug']); role=role_of(request['user']['id'],w['id'])
    if role not in ('owner','admin'):fail(403,'forbidden')
    rows=[r for r in db().execute('SELECT * FROM invitations WHERE workspace_id=?',(w['id'],)).fetchall() if active_inv(r)]
    return web.json_response({'invitations':[invitation_obj(r) for r in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(request):
    w=get_ws(request.match_info['slug']); role=role_of(request['user']['id'],w['id'])
    if role not in ('owner','admin'):fail(403,'forbidden')
    r=db().execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
    if not r:fail(404,'invitation not found')
    with tx() as c:c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(request):
    r=db().execute('SELECT * FROM invitations WHERE code=?',(request.match_info['code'],)).fetchone()
    if not r or not active_inv(r):fail(404,'invitation not found')
    uid=request['user']['id']
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid:fail(403,'targeted invitation')
    w=db().execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
    existing=db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if existing:return web.json_response({'workspace':ws_obj(w),'member':member_obj(existing)})
    with tx() as c:
        cur=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0',(r['code'],))
        if cur.rowcount!=1:fail(404,'invitation not found')
        c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
    m=db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':member_obj(m)})
@routes.get('/api/workspaces/{slug}')
async def detail(request):
    w=get_ws(request.match_info['slug']); uid=request['user']['id']; role=role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': fail(403,'not member')
    priv=request.query.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
    arch=request.query.get('include_archived','').lower() in ('1','true')
    q='SELECT * FROM channels WHERE workspace_id=? AND is_dm=0'
    args=[w['id']]
    if not arch:q+=' AND is_archived=0'
    rows=db().execute(q+' ORDER BY id',args).fetchall()
    rows=[x for x in rows if not x['is_private'] or role in ('owner','admin') and priv or is_ch_member(uid,x['id'])]
    return web.json_response({'workspace':ws_obj(w),'channels':[channel_obj(x) for x in rows],'read_state':[read_state(uid,x['id']) for x in rows]})

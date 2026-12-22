import re
from aiohttp import web
from core import *
routes=web.RouteTableDef()
def caller(req): return req['user']['id']
@routes.post('/api/workspaces')
async def create(req):
    b=await parse_body(req); slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): fail(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): fail(400,'invalid name')
    if mode not in ('open','invite_only'): fail(400,'invalid join_mode')
    c=req.app['db']; t=now()
    try:
        with tx(c):
            c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,caller(req),mode,t))
            wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,caller(req),'owner',t))
            c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,caller(req),t))
            cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,caller(req),t))
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'workspace already exists')
        raise
    return web.json_response({'workspace':ws_obj(get_ws(c,slug)),'general_channel':channel_obj(get_channel(c,cid))},status=201)
@routes.get('/api/workspaces')
async def listing(req):
    c=req.app['db']; rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(caller(req),)).fetchall()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug'])
    if not role_of(c,w['id'],caller(req)): fail(403,'not a member')
    rows=c.execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall()
    return web.json_response({'members':[member_obj(c,x) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch_ws(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); role=role_of(c,w['id'],caller(req))
    if role not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req)
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): fail(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join_mode')
    with tx(c):
        if 'name' in b: c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
        if 'join_mode' in b: c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
    return web.json_response({'workspace':ws_obj(get_ws(c,w['slug']))})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); me=role_of(c,w['id'],caller(req))
    if me not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req); role=b.get('role')
    if role not in ('admin','member','guest'): fail(400,'invalid role')
    uid=as_id(req.match_info['user_id']); target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not target: fail(404,'member not found')
    if target['role']=='owner' or (me=='admin' and target['role']=='admin' and uid!=caller(req)): fail(403,'forbidden')
    with tx(c): c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],uid))
    return web.json_response({'member':member_obj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone())})
import time, datetime, secrets
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); uid=req['user']['id']
    if w['owner_id']!=uid: fail(403,'forbidden')
    b=await parse_body(req); nid=as_id(b.get('new_owner_id'))
    if nid is None: fail(400,'invalid new_owner_id')
    target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],nid)).fetchone()
    if not target or target['role']!='admin': fail(400,'target must be admin')
    with tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],nid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(nid,w['id']))
    return web.json_response({'workspace':ws_obj(get_ws(c,w['slug'])),'member':member_obj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],nid)).fetchone())})
def active_inv(r):
    return not r['revoked'] and int(r['uses'])<int(r['max_uses']) and (r['expires_at'] is None or float(r['expires_at'])>time.time())
def invitation_view(r):
    x=invitation_obj(r)
    if r['expires_at'] is not None:
        x['expires_at']=datetime.datetime.fromtimestamp(float(r['expires_at']),datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    return x
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); role=role_of(c,w['id'],req['user']['id'])
    if role not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req)
    for k in ('max_uses','expires_in_seconds'):
        if k in b and b[k] is not None and (not is_int(b[k]) or (k=='max_uses' and b[k]<1)):
            fail(400,'invalid invitation')
    iid=b.get('invited_user_id'); un=b.get('invited_username')
    if iid is not None and as_id(iid) is None: fail(400,'invalid invited_user_id')
    if un is not None and not isinstance(un,str): fail(400,'invalid invited_username')
    target_id=as_id(iid) if iid is not None else None
    if target_id is not None:
        u=user_by_id(c,target_id)
        if not u: fail(404,'user not found')
    if un is not None:
        u=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
        if not u: fail(404,'user not found')
        if target_id is not None and u['id']!=target_id: fail(400,'targets differ')
        target_id=u['id']
    maxu=b.get('max_uses') if b.get('max_uses') is not None else 1
    if target_id is not None: maxu=1
    created=now(); exp=None
    if b.get('expires_in_seconds') is not None: exp=time.time()+b['expires_in_seconds']
    code=secrets.token_hex(8)
    with tx(c):
        c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],target_id,maxu,0,exp,created))
    return web.json_response({'invitation':invitation_view(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); role=role_of(c,w['id'],req['user']['id'])
    if role not in ('owner','admin'): fail(403,'forbidden')
    rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at',(w['id'],)).fetchall()
    return web.json_response({'invitations':[invitation_view(r) for r in rows if active_inv(r)]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); role=role_of(c,w['id'],req['user']['id'])
    if role not in ('owner','admin'): fail(403,'forbidden')
    r=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: fail(404,'invitation not found')
    with tx(c): c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(req):
    c=req.app['db']; r=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    if not r or not active_inv(r): fail(404,'invitation not found')
    uid=req['user']['id']
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid: fail(403,'invitation targeted')
    w=get_ws(c,c.execute('SELECT slug FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()['slug'])
    existing=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if existing: return web.json_response({'workspace':ws_obj(w),'member':member_obj(c,existing)})
    with tx(c):
        cur=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0 AND (expires_at IS NULL OR expires_at>?)',(r['code'],time.time()))
        if cur.rowcount!=1: fail(404,'invitation not found')
        c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
    m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':member_obj(c,m)})
@routes.get('/api/workspaces/{slug}')
async def workspace_detail(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); uid=req['user']['id']; role=role_of(c,w['id'],uid)
    if not role and w['join_mode']!='open': fail(403,'forbidden')
    incp=req.query.get('include_private','').lower() in ('1','true')
    inca=req.query.get('include_archived','').lower() in ('1','true')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for x in rows:
        if x['is_archived'] and not inca: continue
        if x['is_private'] and not is_ch_member(c,x['id'],uid) and not (role in ('owner','admin') and incp): continue
        if not x['is_private'] or is_ch_member(c,x['id'],uid) or (role in ('owner','admin') and incp): out.append(channel_obj(x))
    return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[read_state(c,uid,x['id']) for x in rows if channel_obj(x) in out]})

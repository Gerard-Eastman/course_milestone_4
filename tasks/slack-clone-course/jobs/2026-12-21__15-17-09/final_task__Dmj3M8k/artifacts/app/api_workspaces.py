import re
from aiohttp import web
from core import *
routes=web.RouteTableDef()
def j(x,status=200): return web.json_response(x,status=status)
def admin(uid,wid):
    r=role_of(uid,wid)
    if r not in ('owner','admin'): fail(403,'forbidden')
    return r
@routes.post('/api/workspaces')
async def create(req):
    b=await parse_body(req); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): fail(400,'invalid slug')
    if not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
    t=now(); uid=req['user']['id']
    with tx() as c:
        w=c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,uid,jm,t)).lastrowid
        c.execute('insert into members values(?,?,?,?)',(w,uid,'owner',t))
        ch=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w,'general',0,0,'',0,uid,t)).lastrowid
        c.execute('insert into channel_members values(?,?,?)',(ch,uid,t))
    return j({'workspace':ws_obj(CONN.execute('select * from workspaces where id=?',(w,)).fetchone()),'general_channel':channel_obj(CONN.execute('select * from channels where id=?',(ch,)).fetchone())},201)
@routes.get('/api/workspaces')
async def listing(req):
    rows=CONN.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(req['user']['id'],)).fetchall()
    return j({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
    w=get_ws(req.match_info['slug'])
    if not role_of(req['user']['id'],w['id']): fail(403,'forbidden')
    return j({'members':[member_obj(x) for x in CONN.execute('select * from members where workspace_id=? order by user_id',(w['id'],))]})
@routes.patch('/api/workspaces/{slug}')
async def patch(req):
    w=get_ws(req.match_info['slug']); admin(req['user']['id'],w['id']); b=await parse_body(req)
    name=b.get('name',w['name']); jm=b.get('join_mode',w['join_mode'])
    if not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
    with tx() as c:c.execute('update workspaces set name=?,join_mode=? where id=?',(name,jm,w['id']))
    return j({'workspace':ws_obj(CONN.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(req):
    w=get_ws(req.match_info['slug']); caller=role_of(req['user']['id'],w['id'])
    if caller not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req); role=b.get('role')
    if role not in ('admin','member','guest'): fail(400,'invalid role')
    tid=as_id(req.match_info['user_id'])
    if tid is None or not CONN.execute('select 1 from users where id=?',(tid,)).fetchone(): fail(404,'user not found')
    target=CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone()
    if not target: fail(404,'member not found')
    if target['role']=='owner': fail(403,'forbidden')
    if caller=='admin' and target['role']=='admin' and tid!=req['user']['id']: fail(403,'forbidden')
    with tx() as c:c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],tid))
    return j({'member':member_obj(CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone())})
import time, datetime, secrets
def active_inv(r):
    return not r['revoked'] and r['uses']<r['max_uses'] and (not r['expires_at'] or r['expires_at']>now())
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    w=get_ws(req.match_info['slug'])
    if role_of(req['user']['id'],w['id'])!='owner': fail(403,'forbidden')
    b=await parse_body(req); tid=as_id(b.get('new_owner_id'))
    if tid is None: fail(400,'invalid owner')
    m=CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone()
    if not m or m['role']!='admin': fail(400,'target must be admin')
    with tx() as c:
        c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],w['owner_id']))
        c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],tid))
        c.execute('update workspaces set owner_id=? where id=?',(tid,w['id']))
    return j({'workspace':ws_obj(CONN.execute('select * from workspaces where id=?',(w['id'],)).fetchone()),'member':member_obj(CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone())})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    w=get_ws(req.match_info['slug']); admin(req['user']['id'],w['id']); b=await parse_body(req)
    mi=b.get('max_uses'); ex=b.get('expires_in_seconds'); iid=b.get('invited_user_id'); iu=b.get('invited_username')
    if mi is not None and (not is_int(mi) or mi<1): fail(400,'invalid max_uses')
    if ex is not None and not is_int(ex): fail(400,'invalid expiry')
    if iid is not None and as_id(iid) is None: fail(400,'invalid user')
    if iu is not None and not isinstance(iu,str): fail(400,'invalid username')
    ui=as_id(iid) if iid is not None else None
    byname=CONN.execute('select id from users where username=?',(iu,)).fetchone() if iu is not None else None
    if iu is not None and not byname: fail(404,'user not found')
    if ui is not None and not user_by_id(ui): fail(404,'user not found')
    if byname and ui is not None and byname['id']!=ui: fail(400,'different users')
    ui=byname['id'] if byname else ui
    created=now(); exp=None
    if ex is not None:
        exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=ex)).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8); mx=1 if ui is not None else (mi or 1)
    with tx() as c:c.execute('insert into invitations values(?,?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],ui,mx,0,exp,0,created))
    return j({'invitation':invitation_obj(CONN.execute('select * from invitations where code=?',(code,)).fetchone())},201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    w=get_ws(req.match_info['slug']); admin(req['user']['id'],w['id'])
    rows=[r for r in CONN.execute('select * from invitations where workspace_id=?',(w['id'],)).fetchall() if active_inv(r)]
    return j({'invitations':[invitation_obj(r) for r in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(req):
    w=get_ws(req.match_info['slug']); admin(req['user']['id'],w['id'])
    r=CONN.execute('select * from invitations where code=? and workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: fail(404,'invitation not found')
    with tx() as c:c.execute('update invitations set revoked=1 where code=?',(r['code'],))
    return j({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(req):
    code=req.match_info['code']; r=CONN.execute('select * from invitations where code=?',(code,)).fetchone()
    if not r or not active_inv(r): fail(404,'invitation not found')
    uid=req['user']['id']
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid: fail(403,'forbidden')
    w=CONN.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
    existing=CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if not existing:
        with tx() as c:
            cur=c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses and revoked=0',(code,))
            if cur.rowcount!=1: fail(404,'invitation not found')
            c.execute('insert or ignore into members values(?,?,?,?)',(w['id'],uid,'member',now()))
        existing=CONN.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    return j({'workspace':ws_obj(w),'member':member_obj(existing)})

@routes.get('/api/workspaces/{slug}')
async def detail(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']; role=role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': fail(403,'forbidden')
    incp=req.query.get('include_private','').lower() in ('1','true')
    inca=req.query.get('include_archived','').lower() in ('1','true')
    allowp=role in ('owner','admin') and incp
    rows=CONN.execute('select * from channels where workspace_id=? order by id',(w['id'],)).fetchall()
    out=[]
    for c in rows:
        if c['is_dm']: continue
        if c['is_archived'] and not inca: continue
        if c['is_private'] and not (is_ch_member(uid,c['id']) or allowp): continue
        out.append(channel_obj(c))
    return j({'workspace':ws_obj(w),'channels':out,'read_state':[read_state(uid,x['id']) for x in rows if (not x['is_dm'] and (not x['is_archived'] or inca) and (not x['is_private'] or is_ch_member(uid,x['id']) or allowp))]})

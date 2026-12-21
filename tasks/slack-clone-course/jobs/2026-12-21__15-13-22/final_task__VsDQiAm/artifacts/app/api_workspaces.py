import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,user_obj,user_by_id,ws_obj,channel_obj,role_of,emit,is_ch_member
routes=web.RouteTableDef()
def member_obj(r):
    u=user_obj(r)
    return {'user_id':int(r['id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':u}
def get_ws(slug):
    r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
@routes.post('/api/workspaces')
async def create_workspace(req):
    b=await parse_body(req); slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or mode not in ('open','invite_only'): fail(400,'invalid workspace')
    uid=req['user']['id']
    try:
        with tx() as c:
            t=now(); w=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,uid,mode,t)).lastrowid
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w,uid,'owner',t))
            ch=c.execute("INSERT INTO channels(workspace_id,name,is_private,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?)",(w,'general',0,'',0,uid,t)).lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch,uid,t))
            wr=c.execute('SELECT * FROM workspaces WHERE id=?',(w,)).fetchone(); cr=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'workspace exists')
        raise
    return web.json_response({'workspace':ws_obj(wr),'general_channel':channel_obj(cr)},status=201)
@routes.get('/api/workspaces')
async def list_workspaces(req):
    rows=db().execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(req['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[ws_obj(r) for r in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def list_members(req):
    w=get_ws(req.match_info['slug'])
    if not role_of(req['user']['id'],w['id']): fail(403,'forbidden')
    rows=db().execute('SELECT u.*,m.role FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)).fetchall()
    return web.json_response({'members':[member_obj(r) for r in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch_workspace(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req)
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): fail(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join_mode')
    vals=[]; args=[]
    for k in ('name','join_mode'):
        if k in b: vals.append(k+'=?'); args.append(b[k])
    if vals:
        with tx() as c:c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']])
        w=db().execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return web.json_response({'workspace':ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']; role=role_of(uid,w['id'])
    if role not in ('owner','admin'): fail(403,'forbidden')
    target=as_id(req.match_info['user_id']); b=await parse_body(req); nr=b.get('role')
    if nr not in ('admin','member','guest'): fail(400,'invalid role')
    old=db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not old: fail(404,'member not found')
    if old['role']=='owner': fail(403,'cannot change owner')
    if role=='admin' and old['role']=='admin' and target!=uid: fail(403,'forbidden')
    with tx() as c:c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],target))
    r=db().execute('SELECT u.*,m.role FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'member':member_obj(r)})

import time
from datetime import datetime, timezone, timedelta
from core import invitation_obj

@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer_ownership(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id'])!='owner': fail(403,'forbidden')
    b=await parse_body(req); target=as_id(b.get('new_owner_id'))
    if target is None: fail(400,'invalid owner')
    r=db().execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not r or r['role']!='admin': fail(400,'target must be admin')
    with tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
        nw=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
        mr=c.execute('SELECT u.*,m.role FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'workspace':ws_obj(nw),'member':member_obj(mr)})

def _inv_target(b):
    iid=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    if b.get('invited_user_id') is not None and iid is None: fail(400,'invalid invited_user_id')
    un=b.get('invited_username')
    if un is not None and not isinstance(un,str): fail(400,'invalid invited_username')
    byid=user_by_id(iid) if iid is not None else None
    byname=db().execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not byid: fail(404,'user not found')
    if un is not None and not byname: fail(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: fail(400,'different users')
    return (byid or byname)['id'] if (byid or byname) else None

@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    b=await parse_body(req)
    for k in ('max_uses','expires_in_seconds'):
        if k in b and b[k] is not None and (not isinstance(b[k],int) or isinstance(b[k],bool) or (k=='max_uses' and b[k]<1)): fail(400,'invalid '+k)
    target=_inv_target(b)
    maxuses=b.get('max_uses') or 1
    if target is not None: maxuses=1
    created=now(); exp=None
    if b.get('expires_in_seconds') is not None:
        exp=(datetime.now(timezone.utc)+timedelta(seconds=b['expires_in_seconds'])).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=__import__('secrets').token_hex(8)
    with tx() as c:
        c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],uid,target,maxuses,0,exp,created))
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return web.json_response({'invitation':invitation_obj(r)},status=201)

def _active(r):
    return r and not r['revoked'] and r['uses']<r['max_uses'] and (r['expires_at'] is None or datetime.now(timezone.utc) < datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')))

@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    rows=db().execute('SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at',(w['id'],))
    return web.json_response({'invitations':[invitation_obj(r) for r in rows if _active(r)]})

@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    r=db().execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: fail(404,'invitation not found')
    with tx() as c:c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return web.json_response({'deleted':True})

@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(req):
    code=req.match_info['code']; uid=req['user']['id']
    with tx() as c:
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
        if not _active(r): fail(404,'invitation not found')
        if r['invited_user_id'] is not None and r['invited_user_id']!=uid: fail(403,'forbidden')
        existing=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
        if existing:
            mr=c.execute('SELECT u.*,m.role FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(r['workspace_id'],uid)).fetchone()
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
        else:
            cur=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0',(code,))
            if cur.rowcount!=1: fail(404,'invitation not found')
            c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(r['workspace_id'],uid,'member',now()))
            mr=c.execute('SELECT u.*,m.role FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(r['workspace_id'],uid)).fetchone()
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':member_obj(mr)})

@routes.get('/api/workspaces/{slug}')
async def workspace_detail(req):
    w=get_ws(req.match_info['slug']); uid=req['user']['id']; role=role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': fail(403,'forbidden')
    q=req.query
    inc_arch=q.get('include_archived','').lower() in ('1','true')
    inc_priv=q.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
    rows=db().execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for r in rows:
        if r['is_archived'] and not inc_arch: continue
        if r['is_private'] and not (inc_priv or is_ch_member(uid,r['id'])): continue
        out.append(channel_obj(r))
    from core import read_state
    return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[read_state(uid,r['id']) for r in rows if (not r['is_archived'] or inc_arch) and (not r['is_private'] or inc_priv or is_ch_member(uid,r['id']))]})

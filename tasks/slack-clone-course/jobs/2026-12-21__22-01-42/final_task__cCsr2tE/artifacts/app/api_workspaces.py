from aiohttp import web
import re
from core import invitation_obj, is_int
from core import db,tx,fail,parse_body,now,as_id,ws_obj,channel_obj,user_obj,user_by_id,get_ws,role_of,member_obj
def admin(c,w,u):
    if role_of(c,w,u) not in ('owner','admin'): fail(403,'forbidden')
async def create_workspace(req):
    b=await parse_body(req); slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): fail(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): fail(400,'invalid name')
    if mode not in ('open','invite_only'): fail(400,'invalid join_mode')
    c=db()
    try:
        with tx(c):
            cur=c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,req['user']['id'],mode,now()))
            wid=cur.lastrowid
            c.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(wid,req['user']['id'],'owner',now()))
            cur=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,req['user']['id'],now()))
            cid=cur.lastrowid
            c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,req['user']['id'],now()))
        return web.json_response({'workspace':ws_obj(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channel_obj(c.execute('select * from channels where id=?',(cid,)).fetchone())},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'workspace exists')
        raise
    finally:c.close()
async def list_workspaces(req):
    c=db(); rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(req['user']['id'],)).fetchall(); c.close()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
async def list_members(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if not role_of(c,w['id'],req['user']['id']): fail(403,'forbidden')
    rows=c.execute('select * from members where workspace_id=? order by user_id',(w['id'],)).fetchall(); out=[member_obj(c,x) for x in rows]; c.close()
    return web.json_response({'members':out})
async def patch_workspace(req):
    b=await parse_body(req); c=db(); w=get_ws(c,req.match_info['slug']); admin(c,w['id'],req['user']['id'])
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join_mode')
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): fail(400,'invalid name')
    with tx(c):
        if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
        if 'join_mode' in b:c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
    x=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone(); c.close(); return web.json_response({'workspace':ws_obj(x)})

async def patch_member(req):
    b=await parse_body(req); role=b.get('role')
    c=db(); w=get_ws(c,req.match_info['slug']); caller=role_of(c,w['id'],req['user']['id'])
    if caller not in ('owner','admin'): fail(403,'forbidden')
    if not isinstance(role,str) or role not in ('admin','member','guest'): fail(400,'invalid role')
    target=as_id(req.match_info['user_id'])
    if target is None or not user_by_id(c,target): fail(404,'user not found')
    old=role_of(c,w['id'],target)
    if not old: fail(404,'member not found')
    if target==w['owner_id']: fail(403,'forbidden')
    if caller=='admin' and old=='admin' and target!=req['user']['id']: fail(403,'forbidden')
    with tx(c): c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target))
    r=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone(); out=member_obj(c,r); c.close(); return web.json_response({'member':out})
import time
def active_inv(r):
    return not r['revoked'] and r['uses']<r['max_uses'] and (r['expires_at'] is None or time.time()<float(r['expires_at']))
def public_inv(r):
    x=invitation_obj(r)
    if x['expires_at'] is not None:
        x['expires_at']=__import__('datetime').datetime.fromtimestamp(float(r['expires_at']),__import__('datetime').timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    return x
async def transfer_ownership(req):
    b=await parse_body(req); c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],req['user']['id'])!='owner': fail(403,'forbidden')
    target=as_id(b.get('new_owner_id'))
    if target is None or role_of(c,w['id'],target)!='admin': fail(400,'target must be admin')
    with tx(c):
        c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],w['owner_id']))
        c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target))
        c.execute('update workspaces set owner_id=? where id=?',(target,w['id']))
    nw=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone(); mr=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
    out={'workspace':ws_obj(nw),'member':member_obj(c,mr)}; c.close(); return web.json_response(out)
async def create_invitation(req):
    b=await parse_body(req); c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],req['user']['id']) not in ('owner','admin'): fail(403,'forbidden')
    mx=b.get('max_uses'); ex=b.get('expires_in_seconds'); iid=b.get('invited_user_id'); un=b.get('invited_username')
    if mx is not None and (not is_int(mx) or mx<1): fail(400,'invalid max_uses')
    if ex is not None and not is_int(ex): fail(400,'invalid expiry')
    if iid is not None and as_id(iid) is None: fail(400,'invalid invited_user_id')
    if un is not None and not isinstance(un,str): fail(400,'invalid invited_username')
    iu=as_id(iid) if iid is not None else None
    byid=user_by_id(c,iu) if iu is not None else None
    byname=c.execute('select * from users where username=?',(un,)).fetchone() if un is not None else None
    if (iid is not None and not byid) or (un is not None and not byname): fail(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: fail(400,'targets differ')
    iu=(byid or byname)['id'] if (byid or byname) else None
    created=now(); exp=str(time.time()+ex) if ex is not None else None; code=__import__('secrets').token_hex(8); maximum=1 if iu is not None else (mx or 1)
    with tx(c): c.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) values(?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],iu,maximum,0,exp,created))
    r=c.execute('select * from invitations where code=?',(code,)).fetchone(); out=public_inv(r); c.close(); return web.json_response({'invitation':out},status=201)
async def list_invitations(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],req['user']['id']) not in ('owner','admin'): fail(403,'forbidden')
    rows=c.execute('select * from invitations where workspace_id=? order by created_at',(w['id'],)); out=[public_inv(r) for r in rows if active_inv(r)]; c.close(); return web.json_response({'invitations':out})
async def revoke_invitation(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],req['user']['id']) not in ('owner','admin'): fail(403,'forbidden')
    r=c.execute('select * from invitations where code=? and workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: fail(404,'invitation not found')
    with tx(c): c.execute('update invitations set revoked=1 where code=?',(r['code'],))
    c.close(); return web.json_response({'deleted':True})
async def accept_invitation(req):
    c=db(); r=c.execute('select * from invitations where code=?',(req.match_info['code'],)).fetchone()
    if not r or not active_inv(r): fail(404,'invitation not found')
    u=req['user']['id']; existing=role_of(c,r['workspace_id'],u)
    if r['invited_user_id'] is not None and r['invited_user_id']!=u: fail(403,'forbidden')
    w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
    if not existing:
        with tx(c):
            cur=c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses and revoked=0',(r['code'],))
            if cur.rowcount!=1: fail(404,'invitation not found')
            c.execute('insert or ignore into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],u,'member',now()))
    mr=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],u)).fetchone()
    out={'workspace':ws_obj(w),'member':member_obj(c,mr)}; c.close(); return web.json_response(out)
async def workspace_detail(req):
    c=db(); w=get_ws(c,req.match_info['slug']); u=req['user']['id']; role=role_of(c,w['id'],u)
    if not role and w['join_mode']=='invite_only': fail(403,'forbidden')
    priv=req.query.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
    arch=req.query.get('include_archived','').lower() in ('1','true')
    q='select * from channels where workspace_id=? and is_dm=0'
    rows=c.execute(q+' order by id asc',(w['id'],)).fetchall(); out=[]
    for r in rows:
        if r['is_archived'] and not arch: continue
        if r['is_private'] and not (priv or role_of(c,w['id'],u) and c.execute('select 1 from channel_members where channel_id=? and user_id=?',(r['id'],u)).fetchone()): continue
        out.append(__import__('core').channel_obj(r))
    from core import read_state as rs
    states=[]
    for r in rows:
        if r['is_archived'] and not arch: continue
        if r['is_private'] and not (priv or c.execute('select 1 from channel_members where channel_id=? and user_id=?',(r['id'],u)).fetchone()): continue
        states.append(rs(c,r['id'],u))
    c.close(); return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':states})

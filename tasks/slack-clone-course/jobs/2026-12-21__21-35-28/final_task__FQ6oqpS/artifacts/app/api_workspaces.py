import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,user_obj,ws_obj,channel_obj,role_of,is_ch_member,read_state
routes=web.RouteTableDef()
def getws(slug):
    c=db(); r=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); c.close()
    if not r: fail(404,'workspace not found')
    return r
def member(r):
    u=user_obj(r); return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':u}
def ch(r): return channel_obj(r)
@routes.post('/api/workspaces')
async def create(request):
    b=parse_body(request); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
    uid=request['user']['id']
    with tx() as c:
        if c.execute('select 1 from workspaces where slug=?',(slug,)).fetchone(): fail(409,'workspace exists')
        t=now(); c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,uid,jm,t)); wid=c.execute('select last_insert_rowid() id').fetchone()['id']
        c.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(wid,uid,'owner',t))
        c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t)); cid=c.execute('select last_insert_rowid() id').fetchone()['id']
        c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,uid,t))
        w=c.execute('select * from workspaces where id=?',(wid,)).fetchone(); cr=c.execute('select * from channels where id=?',(cid,)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'general_channel':ch(cr)},status=201)
@routes.get('/api/workspaces')
async def listing(request):
    c=db(); rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(request['user']['id'],)).fetchall(); c.close()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    w=getws(request.match_info['slug']); c=db(); rows=c.execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? order by m.user_id',(w['id'],)).fetchall(); ok=any(x['user_id']==request['user']['id'] for x in rows); c.close()
    if not ok: fail(403,'not a member')
    return web.json_response({'members':[member(x) for x in rows]})
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    w=getws(request.match_info['slug']); uid=request['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    b=parse_body(request)
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): fail(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join mode')
    with tx() as c:
        if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
        if 'join_mode' in b:c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
        r=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone()
    return web.json_response({'workspace':ws_obj(r)})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patchmember(request):
    w=getws(request.match_info['slug']); uid=request['user']['id']; target=as_id(request.match_info['user_id']); b=parse_body(request)
    role=role_of(uid,w['id'])
    if role not in ('owner','admin'): fail(403,'forbidden')
    if b.get('role') not in ('admin','member','guest'): fail(400,'invalid role')
    c=db(); tr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone(); c.close()
    if not tr: fail(404,'member not found')
    if tr['role']=='owner': fail(403,'owner')
    if role=='admin' and tr['role']=='admin' and target != uid: fail(403,'admin target')
    with tx() as c:
        c.execute('update members set role=? where workspace_id=? and user_id=?',(b['role'],w['id'],target))
        r=c.execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? and m.user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'member':member(r)})

def invitation_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':int(r['created_by']),'created_at':r['created_at']}

@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    w=getws(request.match_info['slug']); uid=request['user']['id']
    if w['owner_id']!=uid: fail(403,'forbidden')
    b=parse_body(request); target=as_id(b.get('new_owner_id'))
    if target is None: fail(400,'invalid target')
    c=db(); tr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone(); c.close()
    if not tr or tr['role']!='admin': fail(400,'target must be admin')
    with tx() as c:
        c.execute("update members set role='admin' where workspace_id=? and user_id=?",(w['id'],uid))
        c.execute("update members set role='owner' where workspace_id=? and user_id=?",(w['id'],target))
        c.execute("update workspaces set owner_id=? where id=?",(target,w['id']))
        nw=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone()
        mr=c.execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? and m.user_id=?',(w['id'],target)).fetchone()
    return web.json_response({'workspace':ws_obj(nw),'member':member(mr)})

@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(request):
    w=getws(request.match_info['slug']); uid=request['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    b=parse_body(request)
    mi=b.get('max_uses'); ex=b.get('expires_in_seconds'); iid=b.get('invited_user_id'); iu=b.get('invited_username')
    if mi is not None and (not isinstance(mi,int) or isinstance(mi,bool) or mi<1): fail(400,'invalid max_uses')
    if ex is not None and (not isinstance(ex,int) or isinstance(ex,bool)): fail(400,'invalid expiry')
    if iid is not None and as_id(iid) is None: fail(400,'invalid user id')
    if iu is not None and not isinstance(iu,str): fail(400,'invalid username')
    c=db(); byid=c.execute('select * from users where id=?',(as_id(iid),)).fetchone() if iid is not None else None
    byname=c.execute('select * from users where username=?',(iu,)).fetchone() if iu is not None else None
    if iid is not None and not byid: c.close(); fail(404,'user not found')
    if iu is not None and not byname: c.close(); fail(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: c.close(); fail(400,'different users')
    target=byid or byname; c.close()
    created=now(); from datetime import datetime, timezone, timedelta
    expires=(datetime.fromisoformat(created.replace('Z','+00:00'))+timedelta(seconds=ex)).isoformat(timespec='milliseconds').replace('+00:00','Z') if ex is not None else None
    code=__import__('secrets').token_hex(8); maxu=1 if target else (mi or 1)
    with tx() as c:
        c.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) values(?,?,?,?,?,?,?,?)',(code,w['id'],uid,target['id'] if target else None,maxu,0,expires,created))
        r=c.execute('select * from invitations where code=?',(code,)).fetchone()
    return web.json_response({'invitation':invitation_obj(r)},status=201)

@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(request):
    w=getws(request.match_info['slug']); uid=request['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    import time
    c=db(); rows=c.execute('select * from invitations where workspace_id=? and revoked=0 and uses<max_uses order by created_at',(w['id'],)).fetchall(); c.close()
    from datetime import datetime, timezone
    rows=[r for r in rows if r['expires_at'] is None or datetime.now(timezone.utc) < datetime.fromisoformat(r['expires_at'].replace('Z','+00:00'))]
    return web.json_response({'invitations':[invitation_obj(r) for r in rows]})

@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_inv(request):
    w=getws(request.match_info['slug']); uid=request['user']['id']
    if role_of(uid,w['id']) not in ('owner','admin'): fail(403,'forbidden')
    with tx() as c:
        r=c.execute('select * from invitations where code=? and workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
        if not r: fail(404,'invitation not found')
        c.execute('update invitations set revoked=1 where code=?',(r['code'],))
    return web.json_response({'deleted':True})

@routes.post('/api/invitations/{code}/accept')
async def accept_inv(request):
    code=request.match_info['code']; uid=request['user']['id']; from datetime import datetime, timezone
    with tx() as c:
        r=c.execute('select i.*,w.* from invitations i join workspaces w on w.id=i.workspace_id where i.code=?',(code,)).fetchone()
        if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and datetime.now(timezone.utc)>=datetime.fromisoformat(r['expires_at'].replace('Z','+00:00'))): fail(404,'invitation not found')
        if r['invited_user_id'] is not None and r['invited_user_id']!=uid: fail(403,'targeted invitation')
        existing=c.execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? and m.user_id=?',(r['workspace_id'],uid)).fetchone()
        if existing:
            mr=existing
        else:
            c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses',(code,))
            if c.execute('select changes()').fetchone()[0]!=1: fail(404,'invitation not found')
            t=now(); c.execute('insert into members values(?,?,?,?)',(r['workspace_id'],uid,'member',t))
            mr=c.execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? and m.user_id=?',(r['workspace_id'],uid)).fetchone()
        w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':member(mr)})

@routes.get('/api/workspaces/{slug}')
async def workspace_detail(request):
    w=getws(request.match_info['slug']); uid=request['user']['id']; role=role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only': fail(403,'forbidden')
    incp=str(request.query.get('include_private','')).lower() in ('1','true')
    inca=str(request.query.get('include_archived','')).lower() in ('1','true')
    c=db(); rows=c.execute('select * from channels where workspace_id=? order by id',(w['id'],)).fetchall(); c.close()
    out=[]
    for r in rows:
        if r['is_archived'] and not inca: continue
        if r['is_dm']: continue
        if r['is_private'] and not (is_ch_member(uid,r['id']) or (incp and role in ('owner','admin'))): continue
        out.append(channel_obj(r))
    return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[read_state(uid,x['id']) for x in out]})

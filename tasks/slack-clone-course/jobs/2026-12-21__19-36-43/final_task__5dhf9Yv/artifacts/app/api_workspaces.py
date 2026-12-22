import sqlite3
import re
import datetime
from aiohttp import web
from core import *
routes=web.RouteTableDef()

def me(request): return request['user']['id']
def require(ws,uid,roles=('owner','admin')):
    r=db.execute('select * from members where workspace_id=? and user_id=?',(ws['id'],uid)).fetchone()
    if not r or r['role'] not in roles: raise ApiError(403,'forbidden')
    return r

@routes.post('/api/workspaces')
async def create(request):
    b=await body(request); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): raise ApiError(400,'invalid workspace')
    uid=me(request)
    try:
        with tx():
            t=now(); c=db.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,uid,jm,t)); wid=c.lastrowid
            db.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(wid,uid,'owner',t))
            c=db.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t)); cid=c.lastrowid
            db.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,uid,t))
        return web.json_response({'workspace':ws_obj(db.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channel_obj(get_channel(cid))},status=201)
    except sqlite3.IntegrityError: raise ApiError(409,'workspace exists')

@routes.get('/api/workspaces')
async def listing(request):
    rows=db.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(me(request),)).fetchall()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})

@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    w=get_ws(request.match_info['slug']); uid=me(request)
    if not db.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone(): raise ApiError(403,'forbidden')
    return web.json_response({'members':[member_obj(x) for x in db.execute('select * from members where workspace_id=? order by user_id',(w['id'],))]})

@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    w=get_ws(request.match_info['slug']); require(w,me(request)); b=await body(request)
    name=w['name']; jm=w['join_mode']
    if 'name' in b:
        name=b['name']
        if not isinstance(name,str) or not name.strip(): raise ApiError(400,'invalid workspace')
    if 'join_mode' in b:
        jm=b['join_mode']
        if jm not in ('open','invite_only'): raise ApiError(400,'invalid workspace')
    with tx(): db.execute('update workspaces set name=?,join_mode=? where id=?',(name,jm,w['id']))
    return web.json_response({'workspace':ws_obj(db.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})

@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(request):
    w=get_ws(request.match_info['slug']); actor=require(w,me(request)); tid=as_id(request.match_info['user_id'])
    b=await body(request); role=b.get('role')
    if role not in ('admin','member','guest'): raise ApiError(400,'invalid role')
    target=db.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone()
    if not target: raise ApiError(404,'member not found')
    if tid==w['owner_id']: raise ApiError(403,'forbidden')
    if actor['role']=='admin' and target['role']=='admin' and tid!=me(request): raise ApiError(403,'forbidden')
    with tx(): db.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],tid))
    return web.json_response({'member':member_obj(db.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone())})

@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(request):
    w=get_ws(request.match_info['slug']); actor=require(w,me(request),('owner','admin','member')); b=await body(request)
    name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if topic is None: topic=''
    if actor['role']=='member' and private is True: raise ApiError(403,'forbidden')
    if actor['role'] == 'guest': raise ApiError(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: raise ApiError(400,'invalid channel')
    try:
        with tx():
            c=db.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,me(request),now())); cid=c.lastrowid
            db.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,me(request),now()))
        return web.json_response({'channel':channel_obj(get_channel(cid))},status=201)
    except sqlite3.IntegrityError: raise ApiError(409,'channel exists')

@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(request):
    c=get_channel(int(request.match_info['id']))
    w=db.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    uid=me(request)
    if c['is_archived']: raise ApiError(423,'channel archived')
    if c['is_private']:
        if is_ch_member(uid,c['id']): return web.json_response({'channel':channel_obj(c)})
        raise ApiError(403,'forbidden')
    m=db.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if not m:
        if w['join_mode']!='open': raise ApiError(403,'forbidden')
        with tx(): db.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],uid,'member',now()))
    elif m['role']=='guest':
        raise ApiError(403,'forbidden')
    with tx():
        inserted=db.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(c['id'],uid,now())).rowcount
        if inserted:
            emit(c['id'],'member.joined',{'user_id':uid,'user':user_obj(user_by_id(uid))})
    return web.json_response({'channel':channel_obj(get_channel(c['id']))})

@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    w=get_ws(request.match_info['slug']); uid=me(request)
    r=role_of(uid,w['id'])
    if r!='owner': raise ApiError(403,'forbidden')
    b=await body(request); tid=as_id(b.get('new_owner_id'))
    target=db.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone() if tid is not None else None
    if not target or target['role']!='admin': raise ApiError(400,'invalid new owner')
    with tx():
        db.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],uid))
        db.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],tid))
        db.execute('update workspaces set owner_id=? where id=?',(tid,w['id']))
    return web.json_response({'workspace':ws_obj(get_ws(w['slug'])),'member':member_obj(db.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone())})

@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(request):
    w=get_ws(request.match_info['slug']); require(w,me(request)); b=await body(request)
    for k in ('max_uses','expires_in_seconds'):
        if k in b and b[k] is not None and (not is_int(b[k]) or (k=='max_uses' and b[k]<1)):
            raise ApiError(400,'invalid invitation')
    iid=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    if b.get('invited_user_id') is not None and iid is None: raise ApiError(400,'invalid invited user')
    un=b.get('invited_username')
    if un is not None and not isinstance(un,str): raise ApiError(400,'invalid invited username')
    byid=user_by_id(iid) if iid is not None else None
    byname=db.execute('select * from users where username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not byid or un is not None and not byname: raise ApiError(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: raise ApiError(400,'different users')
    target=iid or (byname['id'] if byname else None)
    maxuses=b.get('max_uses') if b.get('max_uses') is not None else 1
    if target is not None: maxuses=1
    created=now(); exp=None
    if b.get('expires_in_seconds') is not None:
        exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=b['expires_in_seconds'])).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8)
    with tx():
        db.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,revoked,created_at) values(?,?,?,?,?,?,?,?,?)',(code,w['id'],me(request),target,maxuses,0,exp,0,created))
    return web.json_response({'invitation':invitation_obj(db.execute('select * from invitations where code=?',(code,)).fetchone())},status=201)

@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(request):
    w=get_ws(request.match_info['slug']); require(w,me(request))
    now_dt=datetime.datetime.now(datetime.timezone.utc)
    rows=db.execute('select * from invitations where workspace_id=? and revoked=0 and uses<max_uses order by created_at',(w['id'],)).fetchall()
    rows=[r for r in rows if not r['expires_at'] or now_dt < datetime.datetime.fromisoformat(r['expires_at'].replace('Z','+00:00'))]
    return web.json_response({'invitations':[invitation_obj(r) for r in rows]})

@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(request):
    w=get_ws(request.match_info['slug']); require(w,me(request))
    r=db.execute('select * from invitations where code=? and workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
    if not r: raise ApiError(404,'invitation not found')
    with tx(): db.execute('update invitations set revoked=1 where code=?',(r['code'],))
    return web.json_response({'deleted':True})

@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(request):
    code=request.match_info['code']; uid=me(request)
    with tx():
        r=db.execute('select * from invitations where code=?',(code,)).fetchone()
        expired=r and r['expires_at'] and datetime.datetime.now(datetime.timezone.utc) >= datetime.datetime.fromisoformat(r['expires_at'].replace('Z','+00:00'))
        if not r or r['revoked'] or r['uses']>=r['max_uses'] or expired: raise ApiError(404,'invitation not found')
        if r['invited_user_id'] is not None and r['invited_user_id']!=uid: raise ApiError(403,'forbidden')
        w=get_ws_by_id(r['workspace_id'])
        existing=db.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
        if existing: return web.json_response({'workspace':ws_obj(w),'member':member_obj(existing)})
        changed=db.execute('update invitations set uses=uses+1 where code=? and uses<max_uses',(code,)).rowcount
        if not changed: raise ApiError(404,'invitation not found')
        db.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],uid,'member',now()))
        m=db.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':member_obj(m)})

def get_ws_by_id(wid):
    r=db.execute('select * from workspaces where id=?',(wid,)).fetchone()
    if not r: raise ApiError(404,'workspace not found')
    return r

@routes.get('/api/workspaces/{slug}')
async def workspace_detail(request):
    w=get_ws(request.match_info['slug']); uid=me(request)
    mem=db.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if not mem and w['join_mode']=='invite_only': raise ApiError(403,'forbidden')
    q=request.query
    inc_arch=q.get('include_archived','').lower() in ('1','true')
    inc_priv=q.get('include_private','').lower() in ('1','true') and mem and mem['role'] in ('owner','admin')
    sql='select * from channels where workspace_id=? and is_dm=0'
    args=[w['id']]
    if not inc_arch: sql+=' and is_archived=0'
    rows=db.execute(sql+' order by id',args).fetchall()
    rows=[c for c in rows if not c['is_private'] or (is_ch_member(uid,c['id']) or inc_priv)]
    return web.json_response({'workspace':ws_obj(w),'channels':[channel_obj(c) for c in rows],'read_state':[read_state(uid,c['id']) for c in rows]})

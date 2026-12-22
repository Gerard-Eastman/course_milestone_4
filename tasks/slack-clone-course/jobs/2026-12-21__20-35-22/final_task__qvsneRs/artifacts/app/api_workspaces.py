import re, secrets
from datetime import datetime, timezone, timedelta
from aiohttp import web
from core import db,tx,fail,parse_body,now,ws_obj,user_obj,user_by_id,role_of,as_id
routes=web.RouteTableDef()
def getws(c,slug):
    r=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def member(c,wid,uid):
    r=c.execute('select * from members where workspace_id=? and user_id=?',(wid,uid)).fetchone()
    return r
def ment(c,r):
    u=user_by_id(c,r['user_id'])
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
@routes.post('/api/workspaces')
async def create(request):
    b=parse_body(await request.read()); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): fail(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): fail(400,'invalid name')
    if jm not in ('open','invite_only'): fail(400,'invalid join_mode')
    c=db()
    try:
        with tx(c):
            t=now(); uid=request['user']['id']
            c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,uid,jm,t))
            wid=c.execute('select last_insert_rowid()').fetchone()[0]
            c.execute('insert into members values(?,?,?,?)',(wid,uid,'owner',t))
            c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,uid,t))
            cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?,?)',(cid,uid,t))
            w=c.execute('select * from workspaces where id=?',(wid,)).fetchone(); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
        from core import channel_obj
        return web.json_response({'workspace':ws_obj(w),'general_channel':channel_obj(ch)},status=201)
    finally:c.close()
@routes.get('/api/workspaces')
async def listing(request):
    c=db()
    try:return web.json_response({'workspaces':[ws_obj(x) for x in c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(request['user']['id'],))]})
    finally:c.close()
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    c=db()
    try:
        w=getws(c,request.match_info['slug'])
        if not member(c,w['id'],request['user']['id']): fail(403,'forbidden')
        return web.json_response({'members':[ment(c,x) for x in c.execute('select * from members where workspace_id=? order by user_id',(w['id'],))]})
    finally:c.close()
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    c=db()
    try:
        w=getws(c,request.match_info['slug']); r=member(c,w['id'],request['user']['id'])
        b=parse_body(await request.read())
        if not r or r['role'] not in ('owner','admin'): fail(403,'forbidden')
        sets=[]; vals=[]
        if 'name' in b:
            if not isinstance(b['name'],str) or not b['name'].strip(): fail(400,'invalid name')
            sets.append('name=?'); vals.append(b['name'])
        if 'join_mode' in b:
            if b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join_mode')
            sets.append('join_mode=?'); vals.append(b['join_mode'])
        if sets:
            with tx(c): c.execute('update workspaces set '+','.join(sets)+' where id=?',vals+[w['id']])
        return web.json_response({'workspace':ws_obj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
    finally:c.close()
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patchmember(request):
    tid=as_id(request.match_info['user_id']); c=db()
    try:
        w=getws(c,request.match_info['slug']); actor=member(c,w['id'],request['user']['id'])
        if not actor or actor['role'] not in ('owner','admin'): fail(403,'forbidden')
        b=parse_body(await request.read()); nr=b.get('role')
        if nr not in ('admin','member','guest'): fail(400,'invalid role')
        target=member(c,w['id'],tid)
        if not target: fail(404,'member not found')
        if target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin' and tid!=request['user']['id']): fail(403,'forbidden')
        with tx(c): c.execute('update members set role=? where workspace_id=? and user_id=?',(nr,w['id'],tid))
        return web.json_response({'member':ment(c,c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone())})
    finally:c.close()
import time
from core import invitation_obj,member_obj
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    b=parse_body(await request.read()); c=db()
    try:
        w=getws(c,request.match_info['slug']); actor=member(c,w['id'],request['user']['id'])
        if not actor or actor['role']!='owner': fail(403,'forbidden')
        tid=as_id(b.get('new_owner_id'))
        target=member(c,w['id'],tid)
        if not target or target['role']!='admin': fail(400,'target must be admin')
        with tx(c):
            c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],w['owner_id']))
            c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],tid))
            c.execute('update workspaces set owner_id=? where id=?',(tid,w['id']))
        w=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone()
        return web.json_response({'workspace':ws_obj(w),'member':member_obj(c,c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],tid)).fetchone())})
    finally:c.close()
@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(request):
    b=parse_body(await request.read()); c=db()
    try:
        w=getws(c,request.match_info['slug']); actor=member(c,w['id'],request['user']['id'])
        if not actor or actor['role'] not in ('owner','admin'): fail(403,'forbidden')
        for k in ('max_uses','expires_in_seconds','invited_user_id','invited_username'):
            if k in b and b[k] is not None:
                if k=='max_uses' and (not isinstance(b[k],int) or isinstance(b[k],bool) or b[k]<1): fail(400,'invalid max_uses')
                if k=='expires_in_seconds' and (not isinstance(b[k],int) or isinstance(b[k],bool)): fail(400,'invalid expiry')
                if k=='invited_user_id' and as_id(b[k]) is None: fail(400,'invalid invited_user_id')
                if k=='invited_username' and not isinstance(b[k],str): fail(400,'invalid invited_username')
        iu=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
        un=b.get('invited_username') if b.get('invited_username') is not None else None
        byid=user_by_id(c,iu) if iu is not None else None
        byname=c.execute('select * from users where username=?',(un,)).fetchone() if un is not None else None
        if iu is not None and not byid: fail(404,'user not found')
        if un is not None and not byname: fail(404,'user not found')
        if byid and byname and byid['id']!=byname['id']: fail(400,'different users')
        iu=(byid or byname)['id'] if (byid or byname) else None
        mx=b.get('max_uses') if b.get('max_uses') is not None else 1
        if iu is not None: mx=1
        created=now(); exp=None
        if b.get('expires_in_seconds') is not None:
            exp=(datetime.now(timezone.utc)+timedelta(seconds=b['expires_in_seconds'])).isoformat(timespec='milliseconds').replace('+00:00','Z')
        code=secrets.token_hex(8)
        with tx(c):
            c.execute('insert into invitations values(?,?,?,?,?,?,?,?,?)',(code,w['id'],request['user']['id'],iu,mx,0,exp,0,created))
            r=c.execute('select * from invitations where code=?',(code,)).fetchone()
        return web.json_response({'invitation':invitation_obj(r)},status=201)
    finally:c.close()
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(request):
    c=db()
    try:
        w=getws(c,request.match_info['slug']); a=member(c,w['id'],request['user']['id'])
        if not a or a['role'] not in ('owner','admin'): fail(403,'forbidden')
        t=time.time(); rows=c.execute('select * from invitations where workspace_id=? and revoked=0 and uses<max_uses order by created_at',(w['id'],)).fetchall(); rows=[x for x in rows if x['expires_at'] is None or datetime.fromisoformat(x['expires_at'].replace('Z','+00:00')).timestamp()>t]
        return web.json_response({'invitations':[invitation_obj(x) for x in rows]})
    finally:c.close()
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(request):
    c=db()
    try:
        w=getws(c,request.match_info['slug']); a=member(c,w['id'],request['user']['id'])
        if not a or a['role'] not in ('owner','admin'): fail(403,'forbidden')
        r=c.execute('select * from invitations where code=? and workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
        if not r: fail(404,'invitation not found')
        with tx(c): c.execute('update invitations set revoked=1 where code=?',(r['code'],))
        return web.json_response({'deleted':True})
    finally:c.close()
@routes.post('/api/invitations/{code}/accept')
async def accept(request):
    c=db()
    try:
        r=c.execute('select * from invitations where code=?',(request.match_info['code'],)).fetchone()
        if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp()<=time.time()): fail(404,'invitation not found')
        uid=request['user']['id']
        if r['invited_user_id'] is not None and r['invited_user_id']!=uid: fail(403,'forbidden')
        w=c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
        if not w: fail(404,'workspace not found')
        existing=member(c,w['id'],uid)
        if existing: return web.json_response({'workspace':ws_obj(w),'member':member_obj(c,existing)})
        with tx(c):
            cur=c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses and revoked=0',(r['code'],))
            if cur.rowcount!=1: fail(404,'invitation not found')
            c.execute('insert or ignore into members values(?,?,?,?)',(w['id'],uid,'member',now()))
        m=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
        return web.json_response({'workspace':ws_obj(w),'member':member_obj(c,m)})
    finally:c.close()
@routes.get('/api/workspaces/{slug}')
async def detail(request):
    c=db()
    try:
        w=getws(c,request.match_info['slug']); uid=request['user']['id']; role=role_of(c,w['id'],uid)
        if role is None and w['join_mode']=='invite_only': fail(403,'forbidden')
        incp=request.query.get('include_private','').lower() in ('1','true')
        inca=request.query.get('include_archived','').lower() in ('1','true')
        q='select * from channels where workspace_id=? and is_dm=0'
        rows=c.execute(q+' order by id asc',(w['id'],)).fetchall(); out=[]
        for x in rows:
            if x['is_archived'] and not inca: continue
            if x['is_private'] and not (c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],uid)).fetchone() or (incp and role in ('owner','admin'))): continue
            out.append(__import__('core').channel_obj(x))
        return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[__import__('core').read_state(c,uid,x['id']) for x in rows if (not x['is_archived'] or inca) and (not x['is_private'] or c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],uid)).fetchone() or (incp and role in ('owner','admin'))) ]})
    finally:c.close()

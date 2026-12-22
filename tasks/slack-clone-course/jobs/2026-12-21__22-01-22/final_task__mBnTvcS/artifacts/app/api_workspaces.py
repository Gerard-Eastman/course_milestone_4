import re
from aiohttp import web
from core import db,tx,parse_body,now,ws_obj,user_obj,ApiError,role_of,user_by_id
routes=web.RouteTableDef()
def member_obj(c,r):
    u=user_by_id(c,r['user_id'])
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def getws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: raise ApiError(404,'workspace not found')
    return r
def admin(c,u,w):
    return role_of(c,u,w) in ('owner','admin')
@routes.post('/api/workspaces')
async def create(request):
    b=await parse_body(request); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): raise ApiError(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): raise ApiError(400,'invalid name')
    if jm not in ('open','invite_only'): raise ApiError(400,'invalid join_mode')
    c=db()
    try:
        with tx(c):
            t=now(); cur=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,request['user']['id'],jm,t)); wid=cur.lastrowid
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(wid,request['user']['id'],'owner',t))
            cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,request['user']['id'],t)); cid=cur.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,request['user']['id'],t))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        from core import channel_obj
        return web.json_response({'workspace':ws_obj(w),'general_channel':channel_obj(ch)},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): raise ApiError(409,'slug already exists')
        raise
    finally:c.close()
@routes.get('/api/workspaces')
async def listing(request):
    c=db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(request['user']['id'],)).fetchall(); c.close()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    c=db(); w=getws(c,request.match_info['slug'])
    if not role_of(c,request['user']['id'],w['id']): raise ApiError(403,'forbidden')
    rows=c.execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall(); out=[member_obj(c,x) for x in rows]; c.close()
    return web.json_response({'members':out})
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    b=await parse_body(request); c=db(); w=getws(c,request.match_info['slug'])
    if not admin(c,request['user']['id'],w['id']): raise ApiError(403,'forbidden')
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): raise ApiError(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): raise ApiError(400,'invalid join_mode')
    vals=[]; args=[]
    for k in ('name','join_mode'):
        if k in b: vals.append(k+'=?'); args.append(b[k])
    if vals:
        with tx(c): c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args+[w['id']])
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); c.close(); return web.json_response({'workspace':ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(request):
    c=db(); w=getws(c,request.match_info['slug']); actor=role_of(c,request['user']['id'],w['id'])
    raw=request.match_info['user_id']
    uid=int(raw) if raw.isdigit() else None
    target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid or -1)).fetchone()
    if actor not in ('owner','admin'): raise ApiError(403,'forbidden')
    b=await parse_body(request); role=b.get('role')
    if role not in ('admin','member','guest'): raise ApiError(400,'invalid role')
    if uid is None or not target: raise ApiError(404,'member not found')
    if target['role']=='owner' or (actor=='admin' and target['role']=='admin' and uid != request['user']['id']): raise ApiError(403,'forbidden')
    with tx(c): c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],uid))
    out=member_obj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()); c.close()
    return web.json_response({'member':out})

import time, secrets

def invitation_obj(r):
    exp=r['expires_at']
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':(now_from_epoch(float(exp)) if exp is not None else None),'invited_user_id':(int(r['invited_user_id']) if r['invited_user_id'] is not None else None),'created_by':int(r['created_by']),'created_at':r['created_at']}

def now_from_epoch(v):
    import datetime
    return datetime.datetime.fromtimestamp(v,datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')

@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    b=await parse_body(request); c=db(); w=getws(c,request.match_info['slug'])
    if role_of(c,request['user']['id'],w['id'])!='owner': raise ApiError(403,'forbidden')
    uid=b.get('new_owner_id')
    if uid is None or isinstance(uid,bool) or (not isinstance(uid,int) and not (isinstance(uid,str) and uid.isdigit())): raise ApiError(400,'invalid new owner')
    uid=int(uid); target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not target or target['role']!='admin': raise ApiError(400,'new owner must be admin')
    t=now()
    with tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],request['user']['id']))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],uid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(uid,w['id']))
    w2=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); m=member_obj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()); c.close()
    return web.json_response({'workspace':ws_obj(w2),'member':m})

@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(request):
    b=await parse_body(request); c=db(); w=getws(c,request.match_info['slug'])
    if role_of(c,request['user']['id'],w['id']) not in ('owner','admin'): raise ApiError(403,'forbidden')
    mi=b.get('max_uses'); ei=b.get('expires_in_seconds'); iid=b.get('invited_user_id'); un=b.get('invited_username')
    if mi is not None and (not isinstance(mi,int) or isinstance(mi,bool) or mi<1): raise ApiError(400,'invalid max_uses')
    if ei is not None and (not isinstance(ei,int) or isinstance(ei,bool)): raise ApiError(400,'invalid expiry')
    if iid is not None and (isinstance(iid,bool) or (not isinstance(iid,int) and not (isinstance(iid,str) and iid.isdigit()))): raise ApiError(400,'invalid invited user')
    if un is not None and not isinstance(un,str): raise ApiError(400,'invalid invited username')
    byid=c.execute('SELECT * FROM users WHERE id=?',(int(iid),)).fetchone() if iid is not None else None
    byname=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not byid: raise ApiError(404,'user not found')
    if un is not None and not byname: raise ApiError(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: raise ApiError(400,'users differ')
    target=byid or byname; maxuses=1 if target else (mi if mi is not None else 1)
    created=time.time(); exp=(created+ei if ei is not None else None); code=secrets.token_hex(8); t=now()
    with tx(c): c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],request['user']['id'],target['id'] if target else None,maxuses,0,str(exp) if exp is not None else None,t))
    r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone(); c.close()
    return web.json_response({'invitation':invitation_obj(r)},status=201)

@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(request):
    c=db(); w=getws(c,request.match_info['slug'])
    if role_of(c,request['user']['id'],w['id']) not in ('owner','admin'): raise ApiError(403,'forbidden')
    ts=time.time(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?) ORDER BY created_at',(w['id'],ts)).fetchall(); out=[invitation_obj(x) for x in rows]; c.close()
    return web.json_response({'invitations':out})

@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(request):
    c=db(); w=getws(c,request.match_info['slug'])
    if role_of(c,request['user']['id'],w['id']) not in ('owner','admin'): raise ApiError(403,'forbidden')
    r=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
    if not r: raise ApiError(404,'invitation not found')
    with tx(c): c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    c.close(); return web.json_response({'deleted':True})

@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(request):
    c=db(); r=c.execute('SELECT * FROM invitations WHERE code=?',(request.match_info['code'],)).fetchone()
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and float(r['expires_at'])<=time.time()): raise ApiError(404,'invitation not found')
    uid=request['user']['id']
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid: raise ApiError(403,'invitation targeted')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); existing=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if existing:
        m=member_obj(c,existing); c.close()
        return web.json_response({'workspace':ws_obj(w),'member':m})
    with tx(c):
        cur=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?)',(r['code'],time.time()))
        if cur.rowcount!=1: raise ApiError(404,'invitation not found')
        c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],uid,'member',now()))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); m=member_obj(c,c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()); c.close()
    return web.json_response({'workspace':ws_obj(w),'member':m})

@routes.get('/api/workspaces/{slug}')
async def workspace_detail(request):
    c=db(); w=getws(c,request.match_info['slug']); uid=request['user']['id']; role=role_of(c,uid,w['id'])
    if not role and w['join_mode']=='invite_only': raise ApiError(403,'forbidden')
    incp=request.query.get('include_private','').lower() in ('1','true')
    inca=request.query.get('include_archived','').lower() in ('1','true')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    from core import channel_obj,read_state
    chans=[]
    for r in rows:
        if r['is_dm']: continue
        cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],uid)).fetchone()
        if r['is_archived'] and not inca: continue
        if r['is_private'] and not cm and not (incp and role in ('owner','admin')): continue
        if not r['is_private'] and role is None: pass
        chans.append(channel_obj(r))
    out={'workspace':ws_obj(w),'channels':chans,'read_state':[read_state(c,uid,x['id']) for x in rows if (not x['is_dm'] and (not x['is_archived'] or inca) and (not x['is_private'] or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],uid)).fetchone() or (incp and role in ('owner','admin'))))]}
    c.close(); return web.json_response(out)

import re
from aiohttp import web
from core import db,tx,now,parse_body,user_obj,ws_obj,channel_obj,role_of
routes=web.RouteTableDef()
def jerr(status,msg):
    cls={400:web.HTTPBadRequest,403:web.HTTPForbidden,404:web.HTTPNotFound,409:web.HTTPConflict}.get(status,web.HTTPInternalServerError)
    raise cls(text='{"error":"'+msg+'"}',content_type='application/json')
def member(c,w,u):
    r=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w,u)).fetchone()
    if not r:jerr(403,'forbidden')
    return r
def ment(c,r):
    u=c.execute('SELECT * FROM users WHERE id=?',(r['user_id'],)).fetchone()
    return {'user_id':r['user_id'],'role':r['role'],'username':r['username'],'display_name':r['display_name'],'user':user_obj(u)}
@routes.post('/api/workspaces')
async def create(request):
    x=parse_body(await request.read()); slug=x.get('slug'); name=x.get('name'); mode=x.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): jerr(400,'invalid slug')
    if not isinstance(name,str) or not name.strip(): jerr(400,'invalid name')
    if mode not in ('open','invite_only'): jerr(400,'invalid join_mode')
    c=db()
    try:
        with tx(c):
            c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,request['user']['id'],mode,now()))
            w=c.execute('SELECT * FROM workspaces WHERE id=last_insert_rowid()').fetchone()
            c.execute('INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(w['id'],request['user']['id'],'owner',now()))
            c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w['id'],'general',0,0,'',0,request['user']['id'],now()))
            ch=c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone()
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],request['user']['id'],now()))
        return web.json_response({'workspace':ws_obj(w),'general_channel':channel_obj(ch)},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): jerr(409,'workspace exists')
        raise
    finally:c.close()
@routes.get('/api/workspaces')
async def listing(request):
    c=db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(request['user']['id'],)).fetchall(); c.close()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w:jerr(404,'not found')
    member(c,w['id'],request['user']['id']); rows=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)).fetchall(); out=[ment(c,r) for r in rows]; c.close()
    return web.json_response({'members':out})
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
    x=parse_body(await request.read()); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w:jerr(404,'not found')
    r=role_of(c,w['id'],request['user']['id'])
    if r not in ('owner','admin'):jerr(403,'forbidden')
    if 'name' in x and (not isinstance(x['name'],str) or not x['name'].strip()):jerr(400,'invalid name')
    if 'join_mode' in x and x['join_mode'] not in ('open','invite_only'):jerr(400,'invalid join_mode')
    sets=[]; vals=[]
    for k in ('name','join_mode'):
        if k in x:sets.append(k+'=?'); vals.append(x[k])
    if sets:
        vals.append(w['id'])
        with tx(c):c.execute('UPDATE workspaces SET '+','.join(sets)+' WHERE id=?',vals)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); c.close(); return web.json_response({'workspace':ws_obj(w)})
@routes.patch('/api/workspaces/{slug}/members/{user_id:[0-9]+}')
async def patch_member(request):
    x=parse_body(await request.read()); role=x.get('role')
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w: jerr(404,'not found')
    caller=role_of(c,w['id'],request['user']['id'])
    if caller not in ('owner','admin'): jerr(403,'forbidden')
    if role not in ('admin','member','guest'): jerr(400,'invalid role')
    uid=int(request.match_info['user_id'])
    target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not target: jerr(404,'not found')
    if target['role']=='owner': jerr(403,'forbidden')
    if caller=='admin' and target['role']=='admin' and uid!=request['user']['id']: jerr(403,'forbidden')
    with tx(c): c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],uid))
    r=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    out=ment(c,r); c.close(); return web.json_response({'member':out})
import time, datetime, secrets
def inv_obj(r):
    exp=r['expires_at']
    if exp is not None:
        try: exp=datetime.datetime.fromtimestamp(float(exp),datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
        except Exception: pass
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':exp,'invited_user_id':r['invited_user_id'],'created_by':int(r['created_by']),'created_at':r['created_at']}
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
    x=parse_body(await request.read()); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w:jerr(404,'not found')
    if request['user']['id']!=w['owner_id']:jerr(403,'forbidden')
    uid=x.get('new_owner_id')
    if not isinstance(uid,(int,str)) or isinstance(uid,bool) or (isinstance(uid,str) and not uid.isdigit()):jerr(400,'invalid owner')
    uid=int(uid); t=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not t or t['role']!='admin':jerr(400,'target must be admin')
    with tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],w['owner_id']))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],uid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(uid,w['id']))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    r=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    out=ment(c,r); c.close(); return web.json_response({'workspace':ws_obj(w),'member':out})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(request):
    x=parse_body(await request.read()); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w:jerr(404,'not found')
    if role_of(c,w['id'],request['user']['id']) not in ('owner','admin'):jerr(403,'forbidden')
    mi=x.get('max_uses'); ei=x.get('expires_in_seconds'); iid=x.get('invited_user_id'); un=x.get('invited_username')
    if mi is not None and (not isinstance(mi,int) or isinstance(mi,bool) or mi<1):jerr(400,'invalid max_uses')
    if ei is not None and (not isinstance(ei,int) or isinstance(ei,bool)):jerr(400,'invalid expiry')
    if iid is not None and (not isinstance(iid,(int,str)) or isinstance(iid,bool) or (isinstance(iid,str) and not iid.isdigit())):jerr(400,'invalid user')
    if un is not None and not isinstance(un,str):jerr(400,'invalid username')
    byid=c.execute('SELECT * FROM users WHERE id=?',(int(iid),)).fetchone() if iid is not None else None
    byname=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not byid:jerr(404,'unknown user')
    if un is not None and not byname:jerr(404,'unknown user')
    if byid and byname and byid['id']!=byname['id']:jerr(400,'users differ')
    target=(byid or byname); tid=target['id'] if target else None; maximum=1 if tid else (mi or 1)
    created=now(); exp=None if ei is None else str(time.time()+ei)
    code=secrets.token_hex(8)
    with tx(c):c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],request['user']['id'],tid,maximum,0,exp,created))
    r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone(); c.close()
    return web.json_response({'invitation':inv_obj(r)},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(request):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w:jerr(404,'not found')
    if role_of(c,w['id'],request['user']['id']) not in ('owner','admin'):jerr(403,'forbidden')
    t=time.time(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?) ORDER BY created_at',(w['id'],t)).fetchall()
    out=[inv_obj(r) for r in rows]; c.close(); return web.json_response({'invitations':out})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(request):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w:jerr(404,'not found')
    if role_of(c,w['id'],request['user']['id']) not in ('owner','admin'):jerr(403,'forbidden')
    r=c.execute('SELECT code FROM invitations WHERE code=? AND workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
    if not r:jerr(404,'not found')
    with tx(c):c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    c.close(); return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(request):
    c=db(); r=c.execute('SELECT * FROM invitations WHERE code=?',(request.match_info['code'],)).fetchone()
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and float(r['expires_at'])<=time.time()):jerr(404,'not found')
    uid=request['user']['id']
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid:jerr(403,'forbidden')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); existing=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
    if not existing:
        with tx(c):
            c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(r['code'],))
            if c.execute('SELECT changes()').fetchone()[0]!=1:jerr(404,'not found')
            c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w['id'],uid,'member',now()))
    existing=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],uid)).fetchone()
    out=ment(c,existing); c.close(); return web.json_response({'workspace':ws_obj(w),'member':out})
from core import can_access,read_state
@routes.get('/api/workspaces/{slug}')
async def workspace_detail(request):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w: jerr(404,'not found')
    uid=request['user']['id']; role=role_of(c,w['id'],uid)
    if not role and w['join_mode']=='invite_only': jerr(403,'forbidden')
    incp=request.query.get('include_private','').lower() in ('1','true')
    inca=request.query.get('include_archived','').lower() in ('1','true')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for r in rows:
        if r['is_archived'] and not inca: continue
        if r['is_private'] and not (can_access(c,r['id'],uid) or (incp and role in ('owner','admin'))): continue
        out.append(channel_obj(r))
    states=[read_state(c,uid,r['id']) for r in rows if any(z['id']==r['id'] for z in rows if (not r['is_archived'] or inca) and (not r['is_private'] or can_access(c,r['id'],uid) or (incp and role in ('owner','admin'))))]
    c.close(); return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':states})

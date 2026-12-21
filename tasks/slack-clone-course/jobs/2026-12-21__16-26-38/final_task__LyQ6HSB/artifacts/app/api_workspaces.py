import re
from aiohttp import web
import core
routes=web.RouteTableDef()
def getw(slug):
 r=core.db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
 if not r: core.fail(404,'workspace not found')
 return r
def member(r):
 u=core.user_by_id(r['user_id'])
 return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':core.user_obj(u)}
def ownerish(uid,wid):
 return core.role_of(uid,wid) in ('owner','admin')
@routes.post('/api/workspaces')
async def create(request):
 b=await core.parse_body(request); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
 if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug): core.fail(400,'invalid slug')
 if not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): core.fail(400,'invalid workspace')
 u=request['user']; t=core.now()
 with core.tx() as c:
  try:
   w=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,u['id'],jm,t)).lastrowid
   c.execute('INSERT INTO members VALUES(?,?,?,?)',(w,u['id'],'owner',t))
   cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(w,'general',0,0,'',0,u['id'],t)).lastrowid
   c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,u['id'],t))
  except Exception as e:
   if 'UNIQUE' in str(e): core.fail(409,'workspace exists')
   raise
 return web.json_response({'workspace':core.ws_obj(core.db().execute('SELECT * FROM workspaces WHERE id=?',(w,)).fetchone()),'general_channel':core.channel_obj(core.db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},status=201)
@routes.get('/api/workspaces')
async def listing(request):
 rows=core.db().execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(request['user']['id'],)).fetchall()
 return web.json_response({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}')
async def detail(request):
 w=getw(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
 if not role and w['join_mode']=='invite_only': core.fail(403,'forbidden')
 incp=request.query.get('include_private','').lower() in ('1','true')
 inca=request.query.get('include_archived','').lower() in ('1','true')
 rows=core.db().execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
 out=[]
 for c in rows:
  if c['is_dm']: continue
  if c['is_archived'] and not inca: continue
  if c['is_private'] and not core.is_ch_member(uid,c['id']) and not (role in ('owner','admin') and incp): continue
  out.append(core.channel_obj(c))
 return web.json_response({'workspace':core.ws_obj(w),'channels':out,'read_state':[core.read_state(uid,x['id']) for x in rows if x['id'] in [z['id'] for z in out]]})
@routes.get('/api/workspaces/{slug}/members')
async def members(request):
 w=getw(request.match_info['slug'])
 if not core.role_of(request['user']['id'],w['id']): core.fail(403,'forbidden')
 return web.json_response({'members':[member(x) for x in core.db().execute('SELECT * FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],))]})
@routes.patch('/api/workspaces/{slug}')
async def patch(request):
 w=getw(request.match_info['slug'])
 if not ownerish(request['user']['id'],w['id']): core.fail(403,'forbidden')
 b=await core.parse_body(request); name=w['name']; jm=w['join_mode']
 if 'name' in b:
  name=b['name']
  if not isinstance(name,str) or not name.strip(): core.fail(400,'invalid workspace')
 if 'join_mode' in b:
  jm=b['join_mode']
  if jm not in ('open','invite_only'): core.fail(400,'invalid workspace')
 with core.tx() as c: c.execute('UPDATE workspaces SET name=?,join_mode=? WHERE id=?',(name,jm,w['id']))
 return web.json_response({'workspace':core.ws_obj(core.db().execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patchmember(request):
 w=getw(request.match_info['slug']); uid=request['user']['id']; role=core.role_of(uid,w['id'])
 if role not in ('owner','admin'): core.fail(403,'forbidden')
 target=core.as_id(request.match_info['user_id']); b=await core.parse_body(request); nr=b.get('role')
 if not isinstance(nr,str) or nr not in ('admin','member','guest'): core.fail(400,'invalid role')
 old=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
 if not old: core.fail(404,'member not found')
 if old['role']=='owner': core.fail(403,'owner')
 if role=='admin' and old['role']=='admin' and target!=uid: core.fail(403,'forbidden')
 with core.tx() as c: c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],target))
 return web.json_response({'member':member(core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone())})
import secrets,datetime
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(request):
 w=getw(request.match_info['slug'])
 if core.role_of(request['user']['id'],w['id'])!='owner': core.fail(403,'forbidden')
 b=await core.parse_body(request); target=core.as_id(b.get('new_owner_id'))
 if target is None: core.fail(400,'invalid owner')
 r=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
 if not r or r['role']!='admin': core.fail(400,'target must be admin')
 with core.tx() as c:
  c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],request['user']['id']))
  c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
 nw=core.db().execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
 return web.json_response({'workspace':core.ws_obj(nw),'member':core.member_obj(core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone())})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(request):
 w=getw(request.match_info['slug'])
 if core.role_of(request['user']['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
 b=await core.parse_body(request)
 mx=b.get('max_uses',1)
 if mx is None: mx=1
 if not isinstance(mx,int) or isinstance(mx,bool) or mx<1: core.fail(400,'invalid max_uses')
 ex=b.get('expires_in_seconds')
 if ex is not None and (not isinstance(ex,int) or isinstance(ex,bool)): core.fail(400,'invalid expiration')
 iid=core.as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
 un=b.get('invited_username')
 if b.get('invited_user_id') is not None and iid is None: core.fail(400,'invalid invited user')
 if un is not None and not isinstance(un,str): core.fail(400,'invalid invited username')
 byid=core.user_by_id(iid) if iid is not None else None
 byname=core.db().execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
 if iid is not None and not byid: core.fail(404,'user not found')
 if un is not None and not byname: core.fail(404,'user not found')
 if byid and byname and byid['id']!=byname['id']: core.fail(400,'different users')
 if byname: iid=byname['id']
 if iid is not None: mx=1
 if ex is not None and (not isinstance(ex,int) or isinstance(ex,bool)): core.fail(400,'invalid expiration')
 created=core.now(); expires=None
 if ex is not None:
  d=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=ex)
  expires=d.isoformat(timespec='milliseconds').replace('+00:00','Z')
 code=secrets.token_hex(8)
 with core.tx() as c: c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?,?,?,?)',(code,w['id'],request['user']['id'],iid,mx,0,expires,0,created))
 return web.json_response({'invitation':core.invitation_obj(core.db().execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},status=201)
def active(r):
 return not r['revoked'] and r['uses']<r['max_uses'] and (not r['expires_at'] or core.now()<r['expires_at'])
@routes.get('/api/workspaces/{slug}/invitations')
async def invitations(request):
 w=getw(request.match_info['slug'])
 if core.role_of(request['user']['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
 rows=core.db().execute('SELECT * FROM invitations WHERE workspace_id=?',(w['id'],)).fetchall()
 return web.json_response({'invitations':[core.invitation_obj(r) for r in rows if active(r)]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke(request):
 w=getw(request.match_info['slug'])
 if core.role_of(request['user']['id'],w['id']) not in ('owner','admin'): core.fail(403,'forbidden')
 r=core.db().execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(request.match_info['code'],w['id'])).fetchone()
 if not r: core.fail(404,'invitation not found')
 with core.tx() as c: c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
 return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept(request):
 r=core.db().execute('SELECT * FROM invitations WHERE code=?',(request.match_info['code'],)).fetchone()
 if not r or not active(r): core.fail(404,'invitation not found')
 uid=request['user']['id']
 if r['invited_user_id'] is not None and r['invited_user_id']!=uid: core.fail(403,'forbidden')
 w=core.db().execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
 old=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
 with core.tx() as c:
  if not old:
   q=c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0',(r['code'],))
   if q.rowcount!=1: core.fail(404,'invitation not found')
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
  else: c.execute('SELECT 1')
 m=core.db().execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
 return web.json_response({'workspace':core.ws_obj(w),'member':core.member_obj(m)})

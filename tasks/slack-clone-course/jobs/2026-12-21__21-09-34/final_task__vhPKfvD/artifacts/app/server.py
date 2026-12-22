import os, sys, json, asyncio, traceback, hashlib, secrets, sqlite3
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from aiohttp import web, WSMsgType
import core
import notify
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
routes=web.RouteTableDef()
def j(data,status=200): return web.json_response(data,status=status)
def token_user(req):
    h=req.headers.get('Authorization','')
    if not h.lower().startswith('bearer '): return None
    t=h[7:].strip()
    if not t:return None
    r=core.db().execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
    return r
@web.middleware
async def mw(req,handler):
    if req.path.startswith('/api/') and req.path not in ['/api/health','/api/auth/register','/api/auth/login']:
        if req.path=='/api/ws':
            t=req.query.get('token','')
            u=core.db().execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
        else:u=token_user(req)
        if not u:return j({'error':'unauthorized'},401)
        req['user']=u
    try:return await handler(req)
    except core.Failure as e:return j({'error':e.msg},e.status)
    except sqlite3.IntegrityError:return j({'error':'conflict'},409)
    except web.HTTPException as e:return j({'error':e.reason},e.status)
    except Exception as e:
        traceback.print_exc()
        return j({'error':'internal: '+repr(e)},500)
def body(req):
    return core.parse_body(req._read_bytes if hasattr(req,'_read_bytes') else b'')
async def getbody(req):
    return core.parse_body(await req.read())
@routes.get('/api/health')
async def health(req): return j({'status':'ok','node_id':NODE_ID})
@routes.post('/api/auth/register')
async def register(req):
    b=await getbody(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not __import__('re').fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8: core.fail(400,'invalid registration')
    display=b.get('display_name',u)
    if not isinstance(display,str): core.fail(400,'invalid display_name')
    salt=secrets.token_hex(16); ph=hashlib.sha256((salt+p).encode()).hexdigest(); t=secrets.token_urlsafe(24)
    with core.tx() as c:
        uid=c.execute('insert into users(username,display_name,timezone,avatar_url,status_text,status_emoji,password_salt,password_hash,created_at) values(?,?,?,?,?,?,?,?,?)',(u,display,'UTC','','','',salt,ph,core.now())).lastrowid;c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(t,uid,core.now()))
    r=core.db().execute('select * from users where id=?',(uid,)).fetchone()
    return j({'user':core.user_obj(r),'token':t},201)
@routes.post('/api/auth/login')
async def login(req):
    b=await getbody(req);u=b.get('username');p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str):core.fail(400,'invalid login')
    r=core.db().execute('select * from users where username=?',(u,)).fetchone()
    if not r or hashlib.sha256((r['password_salt']+p).encode()).hexdigest()!=r['password_hash']:return j({'error':'invalid credentials'},401)
    t=secrets.token_urlsafe(24)
    with core.tx() as c:c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(t,r['id'],core.now()))
    return j({'user':core.user_obj(r),'token':t})
@routes.get('/api/auth/me')
async def me(req):return j({'user':core.user_obj(req['user'])})
@routes.get('/')
async def index(req):
    p='/app/static/index.html'
    if os.path.exists(p):return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
LOCAL_SOCKETS=[]
WAKE=asyncio.Event()
async def ws_tail(app):
    pos=core.db().execute('select coalesce(max(seq),0) n from events').fetchone()['n']
    while True:
        try: await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear()
        rows=list(core.db().execute('select seq,channel_id,event_id,payload from events where seq>? order by seq',(pos,)))
        for r in rows:
            pos=r['seq']
            for ws,subs in list(LOCAL_SOCKETS):
                if ws.closed: continue
                if r['channel_id']==0:
                    try: await ws.send_str(r['payload'])
                    except Exception: pass
                    continue
                if r['channel_id'] not in subs or r['event_id']<=subs[r['channel_id']]: continue
                try:
                    await ws.send_str(r['payload'])
                    subs[r['channel_id']]=r['event_id']
                except Exception:
                    try: LOCAL_SOCKETS.remove((ws,subs))
                    except ValueError: pass
@routes.get('/api/ws')
async def websocket(req):
    ws=web.WebSocketResponse()
    conn_id=str(NODE_ID)+':'+secrets.token_hex(12)
    with core.tx() as x: x.execute('insert or replace into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,req['user']['id'],NODE_ID))
    await ws.prepare(req)
    subs={}
    item=(ws,subs)
    LOCAL_SOCKETS.append(item)
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            cid=None
            try:
                x=json.loads(msg.data)
                if not isinstance(x,dict): raise ValueError('invalid JSON')
                typ=x.get('type')
                if typ not in ('subscribe','resume'): raise ValueError('unknown type')
                cid=core.as_id(x.get('channel_id'))
                if cid is None: raise ValueError('invalid channel_id')
                c=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
                if not c: raise ValueError('channel not found')
                if not core.can_reach(c,req['user']['id']): raise ValueError('forbidden')
                if typ=='subscribe':
                    h=core.head(cid)
                    if cid not in subs: subs[cid]=h
                    await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':h})
                else:
                    since=x.get('since_event_id')
                    if not core.is_int(since): raise ValueError('invalid since_event_id')
                    h=core.head(cid)
                    earliest=max(1,h-999)
                    if since+1<earliest:
                        await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                    first=max(earliest,since+1)
                    for r in core.db().execute('select payload from events where channel_id=? and event_id>=? and event_id<=? order by event_id',(cid,first,h)):
                        await ws.send_str(r['payload'])
                    subs[cid]=h
                    await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':h})
            except Exception as e:
                out={'type':'error','error':str(e)}
                if cid is not None: out['channel_id']=cid
                await ws.send_json(out)
    finally:
        try:
            with core.tx() as x: x.execute('delete from presence where conn_id=?',(conn_id,))
        except: pass
        try: LOCAL_SOCKETS.remove(item)
        except ValueError: pass
    return ws

def getws(slug):
    r=core.db().execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not r: core.fail(404,'workspace not found')
    return r
def getch(cid):
    r=core.db().execute('select * from channels where id=?',(cid,)).fetchone()
    if not r: core.fail(404,'channel not found')
    return r
def member_entry(r):
    u=core.db().execute('select * from users where id=?',(r['user_id'],)).fetchone()
    x=core.user_obj(u)
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':x}
@routes.post('/api/workspaces')
async def create_workspace(req):
    b=await getbody(req); slug=b.get('slug'); name=b.get('name'); mode=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not __import__('re').fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or mode not in ('open','invite_only'): core.fail(400,'invalid workspace')
    u=req['user']; t=core.now()
    with core.tx() as c:
        try:
            wid=c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,u['id'],mode,t)).lastrowid
        except sqlite3.IntegrityError: core.fail(409,'workspace exists')
        c.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(wid,u['id'],'owner',t))
        cid=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,'general',0,0,'',0,u['id'],t)).lastrowid
        c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,u['id'],t))
    return j({'workspace':core.ws_obj(core.db().execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':core.channel_obj(core.db().execute('select * from channels where id=?',(cid,)).fetchone())},201)
@routes.get('/api/workspaces')
async def list_workspaces(req):
    rows=core.db().execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=? order by w.id',(req['user']['id'],))
    return j({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def list_members(req):
    w=getws(req.match_info['slug'])
    if not core.role_of(req['user']['id'],w['id']):core.fail(403,'forbidden')
    return j({'members':[member_entry(x) for x in core.db().execute('select * from members where workspace_id=? order by user_id',(w['id'],))]})
@routes.patch('/api/workspaces/{slug}')
async def patch_workspace(req):
    w=getws(req.match_info['slug']); role=core.role_of(req['user']['id'],w['id'])
    if role not in ('owner','admin'):core.fail(403,'forbidden')
    b=await getbody(req)
    name=w['name']; mode=w['join_mode']
    if 'join_mode' in b:
        mode=b['join_mode']
        if mode not in ('open','invite_only'):core.fail(400,'invalid join_mode')
    if 'name' in b:
        name=b['name']
        if not isinstance(name,str) or not name.strip():core.fail(400,'invalid name')
    with core.tx() as c:c.execute('update workspaces set name=?,join_mode=? where id=?',(name,mode,w['id']))
    return j({'workspace':core.ws_obj(core.db().execute('select * from workspaces where id=?',(w['id'],)).fetchone())})

@routes.patch('/api/workspaces/{slug}/members/{user_id}')
async def patch_member(req):
    w=getws(req.match_info['slug']); caller=core.role_of(req['user']['id'],w['id'])
    if caller not in ('owner','admin'):core.fail(403,'forbidden')
    b=await getbody(req); role=b.get('role')
    if role not in ('admin','member','guest'):core.fail(400,'invalid role')
    uid=core.as_id(req.match_info['user_id'])
    target=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if not target:core.fail(404,'member not found')
    if target['role']=='owner':core.fail(403,'forbidden')
    if caller=='admin' and target['role']=='admin' and uid!=req['user']['id']:core.fail(403,'forbidden')
    with core.tx() as c:c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],uid))
    return j({'member':member_entry(core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone())})

@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
    w=getws(req.match_info['slug']); role=core.role_of(req['user']['id'],w['id'])
    if role not in ('owner','admin','member'):core.fail(403,'forbidden')
    b=await getbody(req); name=b.get('name'); private=b.get('is_private',False); topic=b.get('topic','')
    if private is None: private=False
    if topic is None: topic=''
    if private is True and role not in ('owner','admin'):core.fail(403,'forbidden')
    if not isinstance(name,str) or not __import__('re').fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250:core.fail(400,'invalid channel')
    if private and role not in ('owner','admin'):core.fail(403,'forbidden')
    t=core.now()
    with core.tx() as c:
        try:cid=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(w['id'],name,int(private),0,topic,0,req['user']['id'],t)).lastrowid
        except sqlite3.IntegrityError:core.fail(409,'channel exists')
        c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,req['user']['id'],t))
    return j({'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(cid,)).fetchone())},201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join_channel(req):
    c=getch(int(req.match_info['id']))
    if c['is_archived']:core.fail(423,'channel archived')
    uid=req['user']['id']
    in_channel=core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone()
    if c['is_dm']:
        if in_channel:return j({'channel':core.channel_obj(c)})
        core.fail(403,'forbidden')
    w=core.db().execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    role=core.role_of(uid,w['id'])
    if c['is_private']:
        if in_channel:return j({'channel':core.channel_obj(c)})
        core.fail(403,'forbidden')
    if not role:
        if w['join_mode']!='open':core.fail(403,'forbidden')
        with core.tx() as x:x.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],uid,'member',core.now()))
        role='member'
    if role=='guest':core.fail(403,'forbidden')
    if not in_channel:
        with core.tx() as x:
            x.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(c['id'],uid,core.now()))
            u=core.db().execute('select * from users where id=?',(uid,)).fetchone()
            core.emit(x,c['id'],'member.joined',{'user_id':uid,'user':core.user_obj(u)})
    return j({'channel':core.channel_obj(c)})


def exp_epoch(v):
    if not v: return None
    try: return datetime.fromisoformat(v.replace('Z','+00:00')).timestamp()
    except: return float(v)
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer_ownership(req):
    w=getws(req.match_info['slug'])
    if req['user']['id']!=w['owner_id']:core.fail(403,'forbidden')
    b=await getbody(req); uid=core.as_id(b.get('new_owner_id'))
    if uid is None:core.fail(400,'invalid owner')
    target=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if not target or target['role']!='admin':core.fail(400,'target must be admin')
    with core.tx() as c:
        c.execute("update members set role='admin' where workspace_id=? and user_id=?",(w['id'],w['owner_id']))
        c.execute("update members set role='owner' where workspace_id=? and user_id=?",(w['id'],uid))
        c.execute('update workspaces set owner_id=? where id=?',(uid,w['id']))
    nw=core.db().execute('select * from workspaces where id=?',(w['id'],)).fetchone()
    m=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    return j({'workspace':core.ws_obj(nw),'member':member_entry(m)})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(req):
    w=getws(req.match_info['slug']); role=core.role_of(req['user']['id'],w['id'])
    if role not in ('owner','admin'):core.fail(403,'forbidden')
    b=await getbody(req)
    mu=b.get('max_uses'); ex=b.get('expires_in_seconds'); iid=b.get('invited_user_id'); un=b.get('invited_username')
    if mu is not None and (not core.is_int(mu) or mu<1):core.fail(400,'invalid max_uses')
    if ex is not None and not core.is_int(ex):core.fail(400,'invalid expiry')
    if iid is not None and core.as_id(iid) is None:core.fail(400,'invalid invited_user_id')
    if un is not None and not isinstance(un,str):core.fail(400,'invalid invited_username')
    if iid is not None and un is not None:
        a=core.db().execute('select id from users where id=?',(core.as_id(iid),)).fetchone(); z=core.db().execute('select id from users where username=?',(un,)).fetchone()
        if (a and z and a['id']!=z['id']) or (a and not z) or (z and not a):core.fail(400,'target mismatch')
    target=None
    if iid is not None:target=core.db().execute('select id from users where id=?',(core.as_id(iid),)).fetchone()
    elif un is not None:target=core.db().execute('select id from users where username=?',(un,)).fetchone()
    if (iid is not None or un is not None) and not target:core.fail(404,'user not found')
    created=core.now()
    expires=None if ex is None else (datetime.fromisoformat(created.replace('Z','+00:00'))+timedelta(seconds=ex)).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8); maxu=1 if target else (mu if mu is not None else 1)
    with core.tx() as c:c.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,revoked,created_at) values(?,?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],target['id'] if target else None,maxu,0,expires,0,created))
    return j({'invitation':invitation_obj(core.db().execute('select * from invitations where code=?',(code,)).fetchone())},201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(req):
    w=getws(req.match_info['slug']); role=core.role_of(req['user']['id'],w['id'])
    if role not in ('owner','admin'):core.fail(403,'forbidden')
    rows=core.db().execute("select * from invitations where workspace_id=? and revoked=0 and uses<max_uses order by created_at",(w['id'],))
    rows=[x for x in rows if exp_epoch(x['expires_at']) is None or exp_epoch(x['expires_at'])>datetime.now(timezone.utc).timestamp()]
    return j({'invitations':[invitation_obj(x) for x in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(req):
    w=getws(req.match_info['slug']); role=core.role_of(req['user']['id'],w['id'])
    if role not in ('owner','admin'):core.fail(403,'forbidden')
    r=core.db().execute('select * from invitations where code=? and workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r:core.fail(404,'invitation not found')
    with core.tx() as c:c.execute('update invitations set revoked=1 where code=?',(r['code'],))
    return j({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(req):
    r=core.db().execute('select * from invitations where code=?',(req.match_info['code'],)).fetchone()
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and exp_epoch(r['expires_at'])<=datetime.now(timezone.utc).timestamp()):core.fail(404,'invitation not found')
    uid=req['user']['id']
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid:core.fail(403,'forbidden')
    w=core.db().execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone()
    existing=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if existing:return j({'workspace':core.ws_obj(w),'member':member_entry(existing)})
    with core.tx() as c:
        c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses',(r['code'],))
        if c.execute('select changes()').fetchone()[0]!=1:core.fail(404,'invitation not found')
        c.execute('insert or ignore into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],uid,'member',core.now()))
    m=core.db().execute('select * from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    return j({'workspace':core.ws_obj(w),'member':member_entry(m)})


def accessible(uid,c):
    if c['is_dm']:
        return core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone() is not None
    return core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone() is not None or (not c['is_private'] and core.role_of(uid,c['workspace_id']) in ('owner','admin','member'))
def need_access(uid,c):
    if not accessible(uid,c): core.fail(403,'forbidden')
@routes.get('/api/workspaces/{slug}')
async def workspace_detail(req):
    w=getws(req.match_info['slug']); uid=req['user']['id']; role=core.role_of(uid,w['id'])
    if not role and w['join_mode']=='invite_only':core.fail(403,'forbidden')
    incp=req.query.get('include_private','').lower() in ('1','true')
    inca=req.query.get('include_archived','').lower() in ('1','true')
    rows=core.db().execute('select * from channels where workspace_id=? and is_dm=0 order by id',(w['id'],))
    chans=[]
    for c in rows:
        if c['is_archived'] and not inca:continue
        if c['is_private'] and not (core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone() or (incp and role in ('owner','admin'))):continue
        chans.append(core.channel_obj(c))
    return j({'workspace':core.ws_obj(w),'channels':chans,'read_state':[core.read_state(uid,x['id']) for x in chans]})
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    c=getch(int(req.match_info['id']))
    if c['is_archived']:core.fail(423,'channel archived')
    uid=req['user']['id']; w=core.db().execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if not core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone() and w['owner_id']!=uid:core.fail(403,'forbidden')
    b=await getbody(req); topic=b.get('topic',c['topic'])
    if 'topic' in b and (topic is None or not isinstance(topic,str) or len(topic)>250):core.fail(400,'invalid topic')
    with core.tx() as x:
        x.execute('update channels set topic=? where id=?',(topic,c['id']))
        fresh=core.db().execute('select * from channels where id=?',(c['id'],)).fetchone()
        core.emit(x,c['id'],'channel.updated',{'channel':core.channel_obj(fresh)})
    return j({'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(c['id'],)).fetchone())})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave_channel(req):
    c=getch(int(req.match_info['id']))
    if not core.can_reach(c,req['user']['id']): core.fail(404,'channel not found')
    removed=core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],req['user']['id'])).fetchone()
    with core.tx() as x:
        x.execute('delete from channel_members where channel_id=? and user_id=?',(c['id'],req['user']['id']))
        if removed:
            u=core.db().execute('select * from users where id=?',(req['user']['id'],)).fetchone()
            core.emit(x,c['id'],'member.left',{'user_id':req['user']['id'],'user':core.user_obj(u)})
    return j({'channel':core.channel_obj(c)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    c=getch(int(req.match_info['id']));need_access(req['user']['id'],c)
    rows=core.db().execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=? order by u.id',(c['id'],))
    return j({'members':[core.user_obj(x) for x in rows]})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive_channel(req):
    c=getch(int(req.match_info['id']));w=core.db().execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']:core.fail(403,'forbidden')
    with core.tx() as x:
        x.execute('update channels set is_archived=1 where id=?',(c['id'],))
        fresh=core.db().execute('select * from channels where id=?',(c['id'],)).fetchone()
        if not c['is_archived']: core.emit(x,c['id'],'channel.archived',{'channel':core.channel_obj(fresh)})
    return j({'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(c['id'],)).fetchone())})
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive_channel(req):
    c=getch(int(req.match_info['id']));w=core.db().execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']:core.fail(403,'forbidden')
    with core.tx() as x:
        x.execute('update channels set is_archived=0 where id=?',(c['id'],))
        fresh=core.db().execute('select * from channels where id=?',(c['id'],)).fetchone()
        if c['is_archived']: core.emit(x,c['id'],'channel.unarchived',{'channel':core.channel_obj(fresh)})
    return j({'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(c['id'],)).fetchone())})


def limit_cursor(req,kind):
    raw=req.query.get('limit','')
    n=50 if raw=='' else (int(raw) if raw.isdigit() else 0)
    if n<1 or n>200:core.fail(400,'invalid limit')
    cur=core.dec_cursor(req.query.get('cursor'),kind)
    return n,cur
def msgrow(mid):
    return core.db().execute('select * from messages where id=?',(mid,)).fetchone()
def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        z=raw[1:]; m=__import__('re').match(r'(\S+)(.*)',z)
        if not m:return ('', '')
        return m.group(1),m.group(2).strip()
    except: return (None,None)
async def side_command(req,c,cmd,text):
    uid=req['user']['id']; w=core.db().execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not (core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],uid)).fetchone() or (w and w['owner_id']==uid)):core.fail(403,'forbidden')
        if len(text)>250:core.fail(400,'invalid topic')
        with core.tx() as x:
            x.execute('update channels set topic=? where id=?',(text,c['id']))
            fresh=core.db().execute('select * from channels where id=?',(c['id'],)).fetchone()
            core.emit(x,c['id'],'channel.updated',{'channel':core.channel_obj(fresh)})
        return j({'message':None,'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(c['id'],)).fetchone())},201)
    if cmd=='invite':
        m=__import__('re').fullmatch(r'@([A-Za-z0-9_]+)',text or '')
        if not m:core.fail(400,'invalid invite')
        u=core.db().execute('select * from users where username=?',(m.group(1),)).fetchone()
        if not u or not w or not core.role_of(u['id'],w['id']):core.fail(400,'invalid invite')
        existed=core.db().execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],u['id'])).fetchone()
        with core.tx() as x:
            if not existed:
                x.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(c['id'],u['id'],core.now()))
                core.emit(x,c['id'],'member.joined',{'user_id':u['id'],'user':core.user_obj(u)})
        return j({'message':None,'channel':core.channel_obj(c),'invited_user':core.user_obj(u)},201)
    if cmd in ('archive','unarchive'):
        if not w or w['owner_id']!=uid:core.fail(403,'forbidden')
        want=cmd=='archive'
        with core.tx() as x:
            x.execute('update channels set is_archived=? where id=?',(int(want),c['id']))
            if bool(c['is_archived'])!=want:
                fresh=core.db().execute('select * from channels where id=?',(c['id'],)).fetchone()
                core.emit(x,c['id'],'channel.archived' if want else 'channel.unarchived',{'channel':core.channel_obj(fresh)})
        return j({'message':None,'channel':core.channel_obj(core.db().execute('select * from channels where id=?',(c['id'],)).fetchone())},201)
    core.fail(400,'unknown command')

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(req):
    c=getch(int(req.match_info['id']))
    b=await getbody(req); body=b.get('body')
    cmd,text=command_of(body)
    if cmd is not None and cmd not in ('me','shrug','topic','invite','archive','unarchive'):core.fail(400,'unknown command')
    if c['is_archived'] and cmd!='unarchive':core.fail(423,'channel archived')
    if cmd=='unarchive':
        return await side_command(req,c,cmd,text)
    need_access(req['user']['id'],c)
    if cmd in ('topic','invite','archive'): return await side_command(req,c,cmd,text)
    if cmd=='me' and not text:core.fail(400,'invalid command')
    if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    if not isinstance(body,str) or not body.strip():core.fail(400,'invalid body')
    file_ids=b.get('file_ids')
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list) or len(set(map(str,file_ids)))!=len(file_ids): core.fail(400,'invalid file')
    fids=[]
    for fid in file_ids:
        n=core.as_id(fid)
        if n is None: core.fail(400,'invalid file')
        fids.append(n)
    if fids:
        qs=','.join('?'*len(fids)); rows=list(core.db().execute('select * from files where id in ('+qs+') and uploader_id=? and message_id is null',fids+[req['user']['id']]))
        if len(rows)!=len(fids): core.fail(400,'invalid file')
    else: fids=[]
    parent=b.get('parent_id')
    if parent is not None:
        pid=core.as_id(parent)
        if pid is None:core.fail(400,'invalid parent')
        pr=msgrow(pid)
        if not pr or pr['deleted']:core.fail(404,'parent not found')
        if pr['channel_id']!=c['id']:core.fail(400,'wrong channel')
    else:pid=None
    t=core.now()
    with core.tx() as x:
        mid=x.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(c['id'],req['user']['id'],body,pid,t)).lastrowid
        r=msgrow(mid)
        for pos,fid in enumerate(fids): x.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fid))
        m=core.message_obj(msgrow(mid))
        eid=core.emit(x,c['id'],'message.reply' if pid is not None else 'message.created',{'message':m,**({'parent_id':pid} if pid is not None else {})})
        x.execute('update messages set event_id=? where id=?',(eid,mid))
        for mentioned in core.resolve_mentions(body,req['user']['id'],c['workspace_id'],c['id']): x.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,mentioned))
    return j({'message':core.message_obj(msgrow(mid))},201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(req):
    c=getch(int(req.match_info['id']));need_access(req['user']['id'],c); n,last=limit_cursor(req,'messages')
    q='select * from messages where channel_id=? and parent_id is null and deleted=0'
    args=[c['id']]
    if last is not None:q+=' and id<?';args.append(last)
    q+=' order by id desc limit ?';args.append(n+1)
    rows=list(core.db().execute(q,args)); more=len(rows)>n;rows=rows[:n]
    return j({'messages':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def list_replies(req):
    parent=msgrow(int(req.match_info['id']))
    if not parent or parent['deleted']:core.fail(404,'message not found')
    c=getch(parent['channel_id']);need_access(req['user']['id'],c);n,last=limit_cursor(req,'replies')
    q='select * from messages where channel_id=? and parent_id=? and deleted=0';args=[c['id'],parent['id']]
    if last is not None:q+=' and id>?';args.append(last)
    q+=' order by id asc limit ?';args.append(n+1)
    rows=list(core.db().execute(q,args));more=len(rows)>n;rows=rows[:n]
    return j({'replies':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit_message(req):
    r=msgrow(int(req.match_info['id']))
    if not r:core.fail(404,'message not found')
    c=getch(r['channel_id'])
    if c['is_archived']:core.fail(423,'channel archived')
    need_access(req['user']['id'],c)
    if r['author_id']!=req['user']['id']:core.fail(403,'forbidden')
    if r['deleted']:core.fail(409,'message deleted')
    b=await getbody(req);body=b.get('body')
    if not isinstance(body,str) or not body.strip():core.fail(400,'invalid body')
    with core.tx() as x:
        t=core.now();x.execute('update messages set body=?,edited_at=? where id=?',(body,t,r['id']))
        x.execute('delete from mentions where message_id=?',(r['id'],))
        for mentioned in core.resolve_mentions(body,req['user']['id'],c['workspace_id'],c['id']): x.execute('insert into mentions(message_id,user_id) values(?,?)',(r['id'],mentioned))
        m=core.message_obj(msgrow(r['id']));core.emit(x,c['id'],'message.updated',{'message':m})
    return j({'message':core.message_obj(msgrow(r['id']))})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete_message(req):
    r=msgrow(int(req.match_info['id']))
    if not r:core.fail(404,'message not found')
    c=getch(r['channel_id'])
    if c['is_archived']:core.fail(423,'channel archived')
    need_access(req['user']['id'],c)
    w=core.db().execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if r['deleted']:return j({'deleted':True})
    if r['author_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']:core.fail(403,'forbidden')
    with core.tx() as x:
        x.execute('update messages set deleted=1,body=? where id=?',('',r['id']))
        core.scrub_events(x,r)
        core.emit(x,c['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':c['id'],'parent_id':r['parent_id']}})
    return j({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    r=msgrow(int(req.match_info['id']))
    if not r or r['deleted']:core.fail(404,'message not found')
    c=getch(r['channel_id'])
    if c['is_archived']:core.fail(423,'channel archived')
    need_access(req['user']['id'],c);b=await getbody(req);emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji:core.fail(400,'invalid emoji')
    exists=core.db().execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],emoji)).fetchone()
    with core.tx() as x:
        if not exists:
            x.execute('insert into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],req['user']['id'],emoji))
            core.emit(x,c['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':core.message_obj(r)['reactions']})
    return j({'reactions':core.message_obj(msgrow(r['id']))['reactions']})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    r=msgrow(int(req.match_info['id']))
    if not r or r['deleted']:core.fail(404,'message not found')
    c=getch(r['channel_id'])
    if c['is_archived']:core.fail(423,'channel archived')
    need_access(req['user']['id'],c);emoji=req.match_info['emoji']
    exists=core.db().execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],emoji)).fetchone()
    with core.tx() as x:
        if exists:
            x.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],emoji))
            core.emit(x,c['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':core.message_obj(r)['reactions']})
    return j({'reactions':core.message_obj(msgrow(r['id']))['reactions']})


@routes.get('/api/search')
async def search(req):
    q=req.query.get('q','').strip()
    if not q:core.fail(400,'invalid query')
    n,last=limit_cursor(req,'search'); uid=req['user']['id']; wid=req.query.get('workspace_id')
    if wid is not None and core.as_id(wid) is None:core.fail(400,'invalid workspace_id')
    rows=[]
    for r in core.db().execute('select m.*,c.workspace_id from messages m join channels c on c.id=m.channel_id where m.deleted=0 and lower(m.body) like lower(?) escape "\\" order by m.id desc',(('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'),)):
        if wid is not None and r['workspace_id']!=core.as_id(wid):continue
        c=getch(r['channel_id'])
        if not accessible(uid,c):continue
        if last is not None and r['id']>=last:continue
        rows.append(r)
        if len(rows)>=n+1:break
    more=len(rows)>n;rows=rows[:n]
    return j({'results':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    r=msgrow(int(req.match_info['id']))
    if not r or r['deleted']:core.fail(404,'message not found')
    c=getch(r['channel_id'])
    if c['is_archived']:core.fail(423,'channel archived')
    need_access(req['user']['id'],c)
    old=core.db().execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    if old:return j({'pin':{'message_id':old['message_id'],'pinned_by':old['pinned_by'],'pinned_at':old['pinned_at']}})
    t=core.now()
    with core.tx() as x:x.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],c['id'],req['user']['id'],t))
    return j({'pin':{'message_id':r['id'],'pinned_by':req['user']['id'],'pinned_at':t}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    r=msgrow(int(req.match_info['id']))
    if not r or r['deleted']:core.fail(404,'message not found')
    c=getch(r['channel_id'])
    if c['is_archived']:core.fail(423,'channel archived')
    need_access(req['user']['id'],c)
    with core.tx() as x:x.execute('delete from pins where message_id=?',(r['id'],))
    return j({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(req):
    c=getch(int(req.match_info['id']));need_access(req['user']['id'],c);n,last=limit_cursor(req,'pins')
    q='select p.*,m.id mid from pins p join messages m on m.id=p.message_id where p.channel_id=? and m.deleted=0';args=[c['id']]
    if last is not None:q+=' and p.id<?';args.append(last)
    q+=' order by p.id desc limit ?';args.append(n+1)
    rows=list(core.db().execute(q,args));more=len(rows)>n;rows=rows[:n]
    out=[{'message':core.message_obj(msgrow(x['message_id'])),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at'],'message_id':x['message_id']} for x in rows]
    return j({'pins':out,'next_cursor':core.enc_cursor('pins',rows[-1]['id']) if more else None})
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    c=getch(int(req.match_info['id']));need_access(req['user']['id'],c)
    return j({'read_state':core.read_state(req['user']['id'],c['id'])})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    c=getch(int(req.match_info['id']));need_access(req['user']['id'],c);b=await getbody(req);n=b.get('last_read_event_id')
    if not core.is_int(n) or n<0:core.fail(400,'invalid read state')
    old=core.db().execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(req['user']['id'],c['id'])).fetchone()
    value=max(old['last_read_event_id'],n) if old else n
    with core.tx() as x:x.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(req['user']['id'],c['id'],value))
    return j({'read_state':core.read_state(req['user']['id'],c['id'])})


@routes.post('/api/dms')
async def create_dm(req):
    b=await getbody(req); raw=b.get('user_id'); uid=core.as_id(raw)
    if uid is None or uid==req['user']['id']:core.fail(400,'invalid user_id')
    target=core.db().execute('select id from users where id=?',(uid,)).fetchone()
    if not target:core.fail(404,'user not found')
    low,high=sorted((req['user']['id'],uid)); name='dm:%d:%d'%(low,high)
    old=core.db().execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
    if old:return j({'channel_id':old['id']})
    shared=core.db().execute('select min(w.id) wid from workspaces w join members a on a.workspace_id=w.id and a.user_id=? join members b on b.workspace_id=w.id and b.user_id=?',(low,high)).fetchone()['wid']
    with core.tx() as x:
        old=x.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
        if old:return j({'channel_id':old['id']})
        cid=x.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(shared or 0,name,1,1,'',0,req['user']['id'],core.now())).lastrowid
        t=core.now()
        x.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,low,t))
        x.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,high,t))
    return j({'channel_id':cid})


@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'):core.fail(400,'multipart required')
    form=await req.post(); part=form.get('file')
    if not isinstance(part,web.FileField):core.fail(400,'file required')
    data=part.file.read()
    if len(data)>10485760:core.fail(413,'file too large')
    ct=part.content_type or 'application/octet-stream'; name=part.filename or ''
    t=core.now()
    with core.tx() as x:
        fid=x.execute('insert into files(uploader_id,filename,content_type,size,message_id,pos,created_at) values(?,?,?,?,?,?,?)',(req['user']['id'],name,ct,len(data),None,None,t)).lastrowid
        with open('/app/data/files/'+str(fid),'wb') as f:f.write(data)
    return j({'file':core.file_obj(core.db().execute('select * from files where id=?',(fid,)).fetchone())},201)
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    r=core.db().execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
    if not r:core.fail(404,'file not found')
    if not core.can_read_file(r,req['user']['id']):core.fail(403,'forbidden')
    return j({'file':core.file_obj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    r=core.db().execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
    if not r:core.fail(404,'file not found')
    if not core.can_read_file(r,req['user']['id']):core.fail(403,'forbidden')
    safe=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+safe+'"'})


def group_obj(r):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in core.db().execute('select user_id from group_members where group_id=? order by rowid',(r['id'],))]}
def group_check(w,uid):
    if not core.role_of(uid,w['id']):core.fail(403,'forbidden')
def group_users(w,b):
    vals=b.get('user_ids')
    if vals is None:return []
    if not isinstance(vals,list):core.fail(400,'invalid user_ids')
    out=[]
    for v in vals:
        n=core.as_id(v)
        if n is None or not core.db().execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],n)).fetchone():core.fail(400,'invalid user_ids')
        if n not in out: out.append(n)
    return out
def group_fields(b,handle):
    name=b.get('name',handle)
    if name is None:name=handle
    if not isinstance(name,str) or not name.strip() or len(name)>80:core.fail(400,'invalid name')
    return name
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    w=getws(req.match_info['slug']);group_check(w,req['user']['id'])
    return j({'groups':[group_obj(x) for x in core.db().execute('select * from groups where workspace_id=? order by id',(w['id'],))]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    w=getws(req.match_info['slug']);group_check(w,req['user']['id']);b=await getbody(req)
    h=b.get('handle')
    if not isinstance(h,str) or not __import__('re').fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'):core.fail(400,'invalid handle')
    name=group_fields(b,h); ids=group_users(w,b)
    if core.db().execute('select 1 from groups where workspace_id=? and handle=?',(w['id'],h)).fetchone():core.fail(409,'group exists')
    with core.tx() as x:
        gid=x.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],core.now())).lastrowid
        for n in ids:x.execute('insert into group_members(group_id,user_id) values(?,?)',(gid,n))
    return j({'group':group_obj(core.db().execute('select * from groups where id=?',(gid,)).fetchone())},201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    w=getws(req.match_info['slug']);r=core.db().execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:core.fail(404,'group not found')
    if req['user']['id']!=r['created_by'] and req['user']['id']!=w['owner_id']:core.fail(403,'forbidden')
    b=await getbody(req);name=group_fields(b,r['handle']) if 'name' in b else r['name'];ids=group_users(w,b) if 'user_ids' in b else None
    with core.tx() as x:
        x.execute('update groups set name=? where id=?',(name,r['id']))
        if ids is not None:
            x.execute('delete from group_members where group_id=?',(r['id'],))
            for n in ids:x.execute('insert into group_members(group_id,user_id) values(?,?)',(r['id'],n))
    return j({'group':group_obj(core.db().execute('select * from groups where id=?',(r['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    w=getws(req.match_info['slug']);r=core.db().execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:return j({'deleted':True})
    if req['user']['id']!=r['created_by'] and req['user']['id']!=w['owner_id']:core.fail(403,'forbidden')
    with core.tx() as x:
        x.execute('delete from group_members where group_id=?',(r['id'],));x.execute('delete from groups where id=?',(r['id'],))
    return j({'deleted':True})


@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    r=core.db().execute('select * from users where id=?',(int(req.match_info['id']),)).fetchone()
    if not r:core.fail(404,'user not found')
    return j({'user':core.user_obj(r)})
@routes.patch('/api/users/me')
async def patch_me(req):
    b=await getbody(req); allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    vals={}
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str):core.fail(400,'invalid profile')
            if k=='display_name' and (not v.strip() or len(v)<1 or len(v)>80):core.fail(400,'invalid display_name')
            if k=='status_text' and len(v)>100:core.fail(400,'invalid status_text')
            if k=='status_emoji' and len(v)>64:core.fail(400,'invalid status_emoji')
            if k=='avatar_url' and len(v)>500:core.fail(400,'invalid avatar_url')
            if k=='timezone':
                if len(v)<1 or len(v)>64:core.fail(400,'invalid timezone')
                try: ZoneInfo(v)
                except Exception:core.fail(400,'invalid timezone')
            vals[k]=v
    with core.tx() as x:
        if vals:
            x.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',list(vals.values())+[req['user']['id']])
        r=core.db().execute('select * from users where id=?',(req['user']['id'],)).fetchone()
        frame={'type':'user.updated','user':core.user_obj(r)}
        eid=core.head(0)+1
        x.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(0,eid,'user.updated',json.dumps(frame)))
    return j({'user':core.user_obj(r)})

app=web.Application(middlewares=[mw],client_max_size=67108864);app.add_routes(routes)
try:
 import api_static
 app.add_routes(api_static.routes)
except ImportError: pass
async def _startup(app):
    core.ON_COMMIT.extend([WAKE.set,notify.publish])
    app['notify_tasks']=notify.start(WAKE.set)
    app['ws_tail']=asyncio.create_task(ws_tail(app))
async def _cleanup(app):
    app['ws_tail'].cancel()
    for t in app.get('notify_tasks',[]):t.cancel()
app.on_startup.append(_startup);app.on_cleanup.append(_cleanup)
if __name__=='__main__':
    web.run_app(app,host='127.0.0.1',port=PORT)

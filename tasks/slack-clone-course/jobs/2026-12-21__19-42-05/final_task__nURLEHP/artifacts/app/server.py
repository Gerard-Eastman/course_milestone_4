import os,json,hashlib,secrets,asyncio,traceback,re
from datetime import datetime, timezone, timedelta
from aiohttp import web,WSMsgType
import core
NODE=int(os.getenv('NODE_ID','0')); PORT=int(os.getenv('PORT','8000')); sockets=set(); subscriptions={}; ws_positions={}
routes=web.RouteTableDef()
def resp(x,status=200): return web.json_response(x,status=status)
@web.middleware
async def mw(req,handler):
    try:
        public=req.path=='/' or req.path.startswith('/static/') or req.path in ('/api/health','/api/auth/register','/api/auth/login')
        if not public:
            tok=req.headers.get('Authorization','')
            if tok.lower().startswith('bearer '): tok=tok[7:]
            else: tok=req.query.get('token','')
            c=core.db()
            u=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(tok,)).fetchone()
            c.close()
            if not u: return resp({'error':'unauthorized'},401)
            req['user']=u
        return await handler(req)
    except core.Failure as e:
        return resp({'error':e.msg},e.status)
    except web.HTTPException as e:
        return resp({'error':e.reason or 'not found'},e.status)
    except Exception as e:
        traceback.print_exc()
        return resp({'error':'internal: '+repr(e)},500)

async def body(req): return await core.parse_body(req)
@routes.get('/api/ws')
async def ws_handler(req):
    ws=web.WebSocketResponse(); conn_id=secrets.token_hex(12)
    pc=core.db(); pc.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,req['user']['id'],NODE)); pc.close()
    await ws.prepare(req); sockets.add(ws); subscriptions[ws]=set(); ws_positions[ws]={}
    async def error(msg,cid=None):
        z={'type':'error','error':msg}
        if cid is not None:z['channel_id']=cid
        await ws.send_json(z)
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            try:x=json.loads(msg.data)
            except Exception: await error('invalid JSON'); continue
            if not isinstance(x,dict): await error('invalid frame'); continue
            typ=x.get('type'); cid=core.as_id(x.get('channel_id'))
            if typ not in ('subscribe','resume'):
                await error('unknown type',cid); continue
            if cid is None:
                await error('invalid channel_id'); continue
            c=core.db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:
                c.close(); await error('unknown channel',cid); continue
            if ((ch['is_private'] or ch['is_dm']) and not core.can_access(c,ch,req['user']['id'])) or (not ch['is_private'] and not ch['is_dm'] and core.role_of(c,ch['workspace_id'],req['user']['id'])=='guest' and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,req['user']['id'])).fetchone()) or (not ch['is_private'] and not ch['is_dm'] and c.execute('SELECT 1 FROM workspaces WHERE id=? AND join_mode=\'invite_only\'',(ch['workspace_id'],)).fetchone() and not core.role_of(c,ch['workspace_id'],req['user']['id'])):
                c.close(); await error('forbidden',cid); continue
            if typ=='subscribe':
                h=core.head(c,cid); ws_positions[ws].setdefault(cid,h); subscriptions[ws].add(cid); c.close()
                await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':h})
            else:
                since=x.get('since_event_id')
                if not isinstance(since,int) or isinstance(since,bool):
                    c.close(); await error('invalid since_event_id',cid); continue
                h=core.head(c,cid); earliest=max(1,h-999)
                if since+1<earliest: await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                start=max(since+1,earliest)
                rows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=? AND event_id>=? AND event_id<=? ORDER BY event_id',(cid,start,h)).fetchall()
                subscriptions[ws].add(cid); ws_positions[ws][cid]=h; c.close()
                for r in rows: await ws.send_str(r['payload'])
                await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':h})
    finally:
        sockets.discard(ws); subscriptions.pop(ws,None); ws_positions.pop(ws,None)
        pc=core.db(); pc.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,)); pc.close()
    return ws

@routes.get('/')
async def index(req):
    return web.Response(text='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font-family:Arial;background:#f8f8f8;color:#222}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}button{border:0;padding:8px;margin:3px}#app{padding:20px}</style></head><body><div id="app"><header data-testid="workspace-header">Huddle</header><div data-testid="current-user"></div><form data-testid="auth-form" id="auth-modal"><input data-testid="auth-username" name="username"><input data-testid="auth-password" name="password" type="password"><input data-testid="auth-display-name" name="display_name"><div data-testid="auth-error"></div><div data-testid="composer-error"></div><div data-testid="channel-settings-error"></div><div data-testid="workspace-settings-error"></div><div data-testid="members-error"></div><div data-testid="workspace-create-error"></div><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Sign up</button></form><button data-testid="logout-btn" data-button-role="danger">Logout</button><form data-testid="workspace-create-form"><input data-testid="workspace-create-name" name="name"><button data-testid="workspace-create-submit" data-button-role="primary"></button></form><form data-testid="join-workspace-form"><input data-testid="join-workspace-input"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><span data-testid="join-workspace-error"></span></form><aside data-testid="channel-list"><div data-testid="channel-entry"></div></aside><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><form data-testid="create-channel-form" id="create-channel-modal"><input data-testid="create-channel-name" name="name"><div data-testid="create-channel-error"></div><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form><main data-testid="message-list" style="display:none"><div data-testid="empty-state-create-workspace">Create a workspace to begin</div></main><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary">Settings</button><div id="channel-settings-modal"><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><div data-testid="members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button></div><input data-testid="message-input" name="message"><button data-testid="send-btn" data-button-role="primary">Send</button><div data-testid="message"></div><div data-testid="message-body"></div><button data-testid="open-thread-btn">Thread</button><div data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></div><button data-testid="reaction-button"></button><div data-testid="emoji-picker"><button data-testid="emoji-option"></button></div><div id="workspace-settings-modal"><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button></div><button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span></div></body></html>',content_type='text/html')
@routes.get('/static/{name:.*}')
async def static_file(req):
    import os
    name=req.match_info['name'] or 'index.html'
    if name.startswith('/') or '..' in name.split('/'):
        return resp({'error':'not found'},404)
    path='/app/static/'+name
    if not os.path.isfile(path): return resp({'error':'not found'},404)
    return web.FileResponse(path,headers={'Cache-Control':'no-store'})
@routes.get('/api/health')
async def health(req): return resp({'status':'ok','node_id':NODE})
@routes.post('/api/auth/register')
async def register(req):
    x=await body(req); un=x.get('username'); pw=x.get('password')
    if not isinstance(un,str) or not __import__('re').fullmatch(r'[A-Za-z0-9_]{1,64}',un) or not isinstance(pw,str) or len(pw)<8: core.fail(400,'invalid credentials')
    c=core.db()
    if c.execute('SELECT 1 FROM users WHERE username=?',(un,)).fetchone(): c.close(); return resp({'error':'duplicate'},409)
    salt=secrets.token_bytes(16); h=hashlib.pbkdf2_hmac('sha256',pw.encode(),salt,100000); dn=x.get('display_name',un)
    with core.tx(c): c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(un,dn,salt,h)); uid=c.execute('SELECT last_insert_rowid() n').fetchone()['n']
    token=secrets.token_urlsafe(24)
    with core.tx(c): c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(token,uid))
    u=core.user_by_id(c,uid); c.close(); return resp({'user':core.user_obj(u),'token':token},201)
@routes.post('/api/auth/login')
async def login(req):
    x=await body(req); un=x.get('username'); pw=x.get('password')
    if not isinstance(un,str) or not isinstance(pw,str):core.fail(400,'invalid body')
    c=core.db(); u=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
    if not u or hashlib.pbkdf2_hmac('sha256',pw.encode(),u['password_salt'],100000)!=u['password_hash']:c.close(); return resp({'error':'invalid credentials'},401)
    t=secrets.token_urlsafe(24)
    with core.tx(c):c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,u['id']))
    c.close();return resp({'user':core.user_obj(u),'token':t})
@routes.get('/api/auth/me')
async def me(req):return resp({'user':core.user_obj(req['user'])})
@routes.get('/api/users/{id:[0-9]+}')
async def user(req):
    c=core.db();u=core.user_by_id(c,int(req.match_info['id']));c.close()
    if not u:return resp({'error':'not found'},404)
    return resp({'user':core.user_obj(u)})
@routes.patch('/api/users/me')
async def patchme(req):
    x=await body(req); allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; c=core.db()
    if 'timezone' in x and (not isinstance(x['timezone'],str) or x['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo')): core.fail(400,'invalid timezone')
    for k in allowed:
        if k in x and (not isinstance(x[k],str) or (len(x[k])>500 if k=='avatar_url' else len(x[k])>255) or (k=='display_name' and not x[k].strip())): core.fail(400,'invalid profile field')
    vals={k:x[k] for k in allowed if k in x}
    if vals:
        with core.tx(c):c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),req['user']['id']))
    u=core.user_by_id(c,req['user']['id']); uo=core.user_obj(u)
    with core.tx(c):
        geid=core.head(c,0)+1
        c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,geid,'user.updated',json.dumps({'type':'user.updated','user':uo})))
    c.close()
    for ws in list(sockets):
        if not ws.closed:
            try: await ws.send_json({'type':'user.updated','user':uo})
            except Exception: pass
    return resp({'user':uo})
@routes.post('/api/workspaces')
async def create_ws(req):
    x=await body(req); slug=x.get('slug');name=x.get('name'); jm=x.get('join_mode')
    if jm is None: jm='open'
    if not isinstance(slug,str) or not __import__('re').fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'):core.fail(400,'invalid workspace')
    c=core.db()
    if c.execute('SELECT 1 FROM workspaces WHERE slug=?',(slug,)).fetchone():return resp({'error':'duplicate'},409)
    with core.tx(c):
        t=core.now();c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,req['user']['id'],jm,t));wid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO members VALUES(?,?,?,?)',(wid,req['user']['id'],'owner',t));c.execute('INSERT INTO channels(workspace_id,name,created_by,created_at) VALUES(?,?,?,?)',(wid,'general',req['user']['id'],t));cid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,req['user']['id'],t))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone();c.close();return resp({'workspace':core.ws_obj(w),'general_channel':core.channel_obj(ch)},201)
@routes.get('/api/workspaces')
async def list_ws(req):
    c=core.db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(req['user']['id'],)).fetchall();c.close();return resp({'workspaces':[core.ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}')
async def detail(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    uid=req['user']['id']; wr=core.role_of(c,w['id'],uid)
    if not wr and w['join_mode']=='invite_only': c.close(); return resp({'error':'forbidden'},403)
    incp=str(req.query.get('include_private','')).lower() in ('1','true')
    inca=str(req.query.get('include_archived','')).lower() in ('1','true')
    admin=wr in ('owner','admin')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for x in rows:
        if x['is_archived'] and not inca: continue
        if x['is_dm']: continue
        cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],uid)).fetchone()
        if x['is_private'] and not cm and not (incp and admin): continue
        if not x['is_private'] and x['is_archived'] and not inca: continue
        out.append(core.channel_obj(x))
    states=[core.read_state(c,uid,x['id']) for x in rows if core.channel_obj(x) in out]; c.close(); return resp({'workspace':core.ws_obj(w),'channels':out,'read_state':states})
@routes.patch('/api/workspaces/{slug}')
async def patch_workspace(req):
    c=core.db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    role=core.role_of(c,w['id'],req['user']['id'])
    if role not in ('owner','admin'):return resp({'error':'forbidden'},403)
    x=await body(req); vals=[]
    if 'name' in x and (not isinstance(x['name'],str) or not x['name'].strip()):core.fail(400,'invalid name')
    if 'join_mode' in x and x['join_mode'] not in ('open','invite_only'):core.fail(400,'invalid join_mode')
    if 'name' in x: vals.append(('name',x['name']))
    if 'join_mode' in x: vals.append(('join_mode',x['join_mode']))
    if vals:
        with core.tx(c):c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k,v in vals)+' WHERE id=?',tuple(v for k,v in vals)+(w['id'],))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone();c.close();return resp({'workspace':core.ws_obj(w)})
@routes.get('/api/workspaces/{slug}/members')
async def members(req):
    c=core.db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    if not core.role_of(c,w['id'],req['user']['id']):return resp({'error':'forbidden'},403)
    out=[]
    for r in c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)):
        u=core.user_by_id(c,r['user_id']); out.append({'user_id':r['user_id'],'role':r['role'],'username':r['username'],'display_name':r['display_name'],'user':core.user_obj(u)})
    c.close(); return resp({'members':out})
@routes.patch('/api/workspaces/{slug}/members/{user_id:[0-9]+}')
async def patch_member(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    caller=core.role_of(c,w['id'],req['user']['id'])
    if caller not in ('owner','admin'):return resp({'error':'forbidden'},403)
    x=await body(req); role=x.get('role')
    if role not in ('admin','member','guest'):core.fail(400,'invalid role')
    target=core.as_id(req.match_info['user_id']); old=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not old:return resp({'error':'not found'},404)
    if old['role']=='owner':return resp({'error':'forbidden'},403)
    if caller=='admin' and old['role']=='admin' and target!=req['user']['id']:return resp({'error':'forbidden'},403)
    with core.tx(c):c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
    r=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],target)).fetchone();u=core.user_by_id(c,target);c.close()
    return resp({'member':{'user_id':target,'role':r['role'],'username':r['username'],'display_name':r['display_name'],'user':core.user_obj(u)}})
@routes.post('/api/workspaces/{slug}/channels')
async def create_ch(req):
    x=await body(req);c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    role=core.role_of(c,w['id'],req['user']['id'])
    if role not in ('owner','admin','member'):return resp({'error':'forbidden'},403)
    n=x.get('name'); topic=x.get('topic',''); private=x.get('is_private',False)
    if topic is None: topic=''
    if private is None: private=False
    if private is True and role not in ('owner','admin'):return resp({'error':'forbidden'},403)
    if not isinstance(private,bool): core.fail(400,'invalid channel')
    if not isinstance(n,str) or not __import__('re').fullmatch(r'[a-z0-9-]{1,32}',n) or not isinstance(topic,str) or len(topic)>250:core.fail(400,'invalid channel')
    if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],n)).fetchone():return resp({'error':'duplicate'},409)
    with core.tx(c):c.execute('INSERT INTO channels(workspace_id,name,is_private,topic,created_by,created_at) VALUES(?,?,?,?,?,?)',(w['id'],n,private,topic,req['user']['id'],core.now()));cid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,req['user']['id'],core.now()))
    r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone();c.close();return resp({'channel':core.channel_obj(r)},201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    c=core.db();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if ch['is_archived']:return resp({'error':'archived'},423)
    uid=req['user']['id']; cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
    if ch['is_dm']:
        c.close()
        return resp({'channel':core.channel_obj(ch)}) if cm else resp({'error':'forbidden'},403)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    wr=core.role_of(c,w['id'],uid)
    if ch['is_private']:return resp({'channel':core.channel_obj(ch)}) if cm else resp({'error':'forbidden'},403)
    if not wr:
        if w['join_mode']!='open':return resp({'error':'forbidden'},403)
        with core.tx(c):c.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],uid,'member',core.now()))
        wr='member'
    if wr=='guest':return resp({'error':'forbidden'},403)
    with core.tx(c):
        before=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
        c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],uid,core.now()))
        if not before:
            u=core.user_by_id(c,uid)
            core.emit(c,ch['id'],'member.joined',{'user_id':uid,'user':core.user_obj(u)})
    c.close();return resp({'channel':core.channel_obj(ch)})
@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    c=core.db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if ch['is_archived']:return resp({'error':'archived'},423)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if not (c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id'])).fetchone() or w['owner_id']==req['user']['id']):return resp({'error':'forbidden'},403)
    x=await body(req)
    if 'topic' in x and (x['topic'] is None or not isinstance(x['topic'],str) or len(x['topic'])>250):core.fail(400,'invalid topic')
    if 'topic' in x:
        with core.tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(x['topic'],ch['id']))
            ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit(c,ch['id'],'channel.updated',{'channel':core.channel_obj(ch2)})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone();c.close();return resp({'channel':core.channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave(req):
    c=core.db();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if ch['is_private'] and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id'])).fetchone(): c.close(); return resp({'error':'not found'},404)
    if not ch['is_private'] and c.execute('SELECT 1 FROM workspaces WHERE id=? AND join_mode=\'invite_only\'',(ch['workspace_id'],)).fetchone() and not core.role_of(c,ch['workspace_id'],req['user']['id']): c.close(); return resp({'error':'not found'},404)
    with core.tx(c):
        removed=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id'])).rowcount
        if removed:
            u=core.user_by_id(c,req['user']['id'])
            core.emit(c,ch['id'],'member.left',{'user_id':req['user']['id'],'user':core.user_obj(u)})
    c.close();return resp({'channel':core.channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    c=core.db();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    out=[core.user_obj(core.user_by_id(c,r['user_id'])) for r in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY user_id',(ch['id'],))]
    c.close();return resp({'members':out})
async def set_archive(req,val):
    c=core.db();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=req['user']['id']:return resp({'error':'forbidden'},403)
    with core.tx(c):
        changed=bool(ch['is_archived']!=val)
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
        ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        if changed: core.emit(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_obj(ch)})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone();c.close();return resp({'channel':core.channel_obj(ch)})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await set_archive(req,1)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await set_archive(req,0)
def parse_limit(req):
    v=req.query.get('limit','')
    if v=='': return 50
    if not v.isdigit() or not 1<=int(v)<=200: core.fail(400,'invalid limit')
    return int(v)
def reactions_for(c,mid):
    out=[]
    for r in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)):
        z=next((x for x in out if x['emoji']==r['emoji']),None)
        if z: z['count']+=1; z['user_ids'].append(r['user_id'])
        else: out.append({'emoji':r['emoji'],'count':1,'user_ids':[r['user_id']]})
    return out
def cursor_value(req,kind):
    return core.dec_cursor(req.query.get('cursor'),kind)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def messages(req):
    c=core.db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    lim=parse_limit(req); last=cursor_value(req,'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[ch['id']]
    if last is not None:q+=' AND id<?';args.append(last)
    q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    out=[core.message_obj(c,r) for r in rows]; nxt=core.enc_cursor('messages',rows[-1]['id']) if more and rows else None
    c.close();return resp({'messages':out,'next_cursor':nxt})
def command_of(body):
    if not isinstance(body,str) or not body.startswith('/') or body.startswith('//'): return None,None
    m=__import__('re').match(r'^/([^\s]*)(?:\s+(.*))?$',body,re.S)
    if not m:return None,None
    return m.group(1),(m.group(2) or '').strip()
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def postmsg(req):
    x=await body(req); c=core.db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    b=x.get('body'); cmd,text=command_of(b)
    if ch['is_archived'] and cmd!='unarchive':return resp({'error':'archived'},423)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    if isinstance(b,str) and b.startswith('/') and not b.startswith('//') and (not cmd or cmd not in ('me','shrug','topic','invite','archive','unarchive')):core.fail(400,'unknown command')
    if cmd in ('me','topic','invite') and cmd=='me' and not text:core.fail(400,'empty command')
    if cmd=='shrug': b=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    elif cmd=='topic':
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if req['user']['id']!=w['owner_id'] and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id'])).fetchone():return resp({'error':'forbidden'},403)
        if len(text)>250:core.fail(400,'invalid topic')
        with core.tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            eid=core.emit(c,ch['id'],'channel.updated',{'channel':core.channel_obj(ch)})
        c.close();return resp({'message':None,'channel':core.channel_obj(ch)},201)
    elif cmd=='invite':
        import re
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text):core.fail(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if not u or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():core.fail(400,'invalid invite')
        if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone():
            with core.tx(c):
                c.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],u['id'],core.now()))
                core.emit(c,ch['id'],'member.joined',{'user_id':u['id'],'user':core.user_obj(u)})
        c.close();return resp({'message':None,'invited_user':core.user_obj(u),'channel':core.channel_obj(ch)},201)
    elif cmd in ('archive','unarchive'):
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if not w or req['user']['id']!=w['owner_id']:return resp({'error':'forbidden'},403)
        val=1 if cmd=='archive' else 0
        if ch['is_archived']!=val:
            with core.tx(c):
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
                ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                core.emit(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_obj(ch)})
        c.close();return resp({'message':None,'channel':core.channel_obj(ch)},201)
    if not isinstance(b,str) or not b.strip():core.fail(400,'empty message')
    fids=x.get('file_ids'); fids=[] if fids is None else fids
    if not isinstance(fids,list):core.fail(400,'invalid files')
    file_rows=[]; seen=set()
    for fid in fids:
        fi=core.as_id(fid)
        if fi is None or fi in seen:core.fail(400,'invalid file')
        seen.add(fi); fr=c.execute('SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fi,req['user']['id'])).fetchone()
        if not fr:core.fail(400,'invalid file')
        file_rows.append(fr)
    par=x.get('parent_id')
    if par is not None:
        if core.as_id(par) is None:core.fail(400,'invalid parent')
        par=core.as_id(par); pr=c.execute('SELECT * FROM messages WHERE id=?',(par,)).fetchone()
        if not pr or pr['deleted']:return resp({'error':'not found'},404)
        if pr['channel_id']!=ch['id']:core.fail(400,'parent channel mismatch')
    with core.tx(c):
        eid=core.emit(c,ch['id'],'message.reply' if par else 'message.created',{})
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,event_id,created_at) VALUES(?,?,?,?,?,?)',(ch['id'],req['user']['id'],b,par,eid,core.now()))
        mid=c.execute('SELECT last_insert_rowid() n').fetchone()['n']
        for pos,fr in enumerate(file_rows):c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,fr['id']))
        for uid in core.resolve_mentions(c,ch['id'],b,req['user']['id'],ch['workspace_id']):
            if uid != req['user']['id']: c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,uid))
        rr=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); frame={'type':'message.reply' if par else 'message.created','event_id':eid,'channel_id':ch['id'],'message':core.message_obj(c,rr)}
        if par:frame['parent_id']=par
        c.execute('UPDATE events SET payload=? WHERE channel_id=? AND event_id=?',(json.dumps(frame),ch['id'],eid))
    o=core.message_obj(c,rr);c.close();return resp({'message':o},201)
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    c=core.db(); parent=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not parent or parent['deleted']:return resp({'error':'not found'},404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(parent['channel_id'],)).fetchone()
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    lim=parse_limit(req);last=cursor_value(req,'replies');q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';args=[parent['id']]
    if last is not None:q+=' AND id>?';args.append(last)
    q+=' ORDER BY id ASC LIMIT ?';args.append(lim+1);rows=c.execute(q,args).fetchall();more=len(rows)>lim;rows=rows[:lim]
    out=[core.message_obj(c,r) for r in rows];nxt=core.enc_cursor('replies',rows[-1]['id']) if more and rows else None;c.close()
    return resp({'replies':out,'next_cursor':nxt})
@routes.patch('/api/messages/{id:[0-9]+}')
async def editmsg(req):
    c=core.db();r=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r:return resp({'error':'not found'},404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if ch['is_archived']:return resp({'error':'archived'},423)
    if r['author_id']!=req['user']['id']:return resp({'error':'forbidden'},403)
    if r['deleted']:return resp({'error':'deleted'},409)
    x=await body(req);b=x.get('body')
    if not isinstance(b,str) or not b.strip():core.fail(400,'empty message')
    with core.tx(c):
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b,core.now(),r['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        for uid in core.resolve_mentions(c,ch['id'],b,r['author_id'],ch['workspace_id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],uid))
        rr=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()
        eid=core.head(c,ch['id'])+1
        frame={'type':'message.updated','event_id':eid,'channel_id':ch['id'],'message':core.message_obj(c,rr)}
        c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(ch['id'],eid,'message.updated',json.dumps(frame)))
    r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); o=core.message_obj(c,r)
    c.close(); return resp({'message':o})
@routes.delete('/api/messages/{id:[0-9]+}')
async def deletemsg(req):
    c=core.db();r=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r:return resp({'error':'not found'},404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if ch['is_archived']:return resp({'error':'archived'},423)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if r['author_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']:return resp({'error':'forbidden'},403)
    if not r['deleted']:
        with core.tx(c):
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
            core.emit(c,ch['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    c.close();return resp({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def addreaction(req):
    c=core.db();r=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r or r['deleted']:return resp({'error':'not found'},404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if ch['is_archived']:return resp({'error':'archived'},423)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    x=await body(req);e=x.get('emoji')
    if not isinstance(e,str) or not e:core.fail(400,'invalid emoji')
    existed=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e)).fetchone()
    with core.tx(c):
        if not existed:
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],req['user']['id'],e))
            rs=reactions_for(c,r['id']); eid=core.emit(c,ch['id'],'reaction.added',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':rs})
    out=reactions_for(c,r['id']);c.close();return resp({'reactions':out})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def removereaction(req):
    c=core.db();r=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r or r['deleted']:return resp({'error':'not found'},404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if ch['is_archived']:return resp({'error':'archived'},423)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    e=req.match_info['emoji']; existed=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e)).fetchone()
    with core.tx(c):
        if existed:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e))
            rs=reactions_for(c,r['id']); eid=core.emit(c,ch['id'],'reaction.removed',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':rs})
    out=reactions_for(c,r['id']);c.close();return resp({'reactions':out})
@routes.get('/api/search')
async def search(req):
    q=req.query.get('q','').strip()
    if not q:core.fail(400,'empty query')
    c=core.db(); wid=req.query.get('workspace_id')
    if wid is not None and core.as_id(wid) is None:core.fail(400,'invalid workspace')
    lim=parse_limit(req); last=cursor_value(req,'search')
    rows=[]
    for r in c.execute('SELECT m.*,ch.workspace_id FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE ? ESCAPE "\\" ORDER BY m.id DESC',('%'+q.lower().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',)):
        ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
        if (wid is None or ch['workspace_id']==int(wid)) and core.can_access(c,ch,req['user']['id']) and (last is None or r['id']<last): rows.append(r)
    more=len(rows)>lim; rows=rows[:lim]; out=[core.message_obj(c,r) for r in rows]; nxt=core.enc_cursor('search',rows[-1]['id']) if more and rows else None;c.close()
    return resp({'results':out,'next_cursor':nxt})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    c=core.db();r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(req.match_info['id']),)).fetchone()
    if not r:return resp({'error':'not found'},404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if ch['is_archived']:return resp({'error':'archived'},423)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    if not x:
        with core.tx(c):c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],ch['id'],req['user']['id'],core.now()))
        x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    c.close();return resp({'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    c=core.db();r=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r or r['deleted']:return resp({'error':'not found'},404)
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if ch['is_archived']:return resp({'error':'archived'},423)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    with core.tx(c):c.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    c.close();return resp({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def pins(req):
    c=core.db();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    lim=parse_limit(req);last=cursor_value(req,'pins');q='SELECT * FROM pins WHERE channel_id=?';args=[ch['id']]
    if last is not None:q+=' AND id<?';args.append(last)
    q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1);rows=c.execute(q,args).fetchall();more=len(rows)>lim;rows=rows[:lim];out=[]
    for x in rows:
        m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(x['message_id'],)).fetchone()
        if m:out.append({'message':core.message_obj(c,m),'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
    nxt=core.enc_cursor('pins',rows[-1]['id']) if more and rows else None;c.close();return resp({'pins':out,'next_cursor':nxt})
@routes.get('/api/channels/{id:[0-9]+}/read')
async def getread(req):
    c=core.db();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    x=core.read_state(c,req['user']['id'],ch['id']);c.close();return resp({'read_state':x})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def postread(req):
    c=core.db();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:return resp({'error':'not found'},404)
    if not core.can_access(c,ch,req['user']['id']):return resp({'error':'forbidden'},403)
    x=await body(req);n=x.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0:core.fail(400,'invalid read state')
    old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(req['user']['id'],ch['id'])).fetchone()
    if not old or n>old['last_read_event_id']:
        with core.tx(c):c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(req['user']['id'],ch['id'],n))
    x=core.read_state(c,req['user']['id'],ch['id']);c.close();return resp({'read_state':x})
@routes.post('/api/dms')
async def create_dm(req):
    x=await body(req); other=core.as_id(x.get('user_id'))
    if other is None or other==req['user']['id']:core.fail(400,'invalid user_id')
    c=core.db(); u=core.user_by_id(c,other)
    if not u:return resp({'error':'not found'},404)
    low,high=sorted((req['user']['id'],other)); name=f'dm:{low}:{high}'
    old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
    if old:c.close();return resp({'channel_id':old['id']})
    ws=c.execute('SELECT min(m1.workspace_id) wid FROM members m1 JOIN members m2 ON m2.workspace_id=m1.workspace_id WHERE m1.user_id=? AND m2.user_id=?',(req['user']['id'],other)).fetchone()['wid']; ws=0 if ws is None else int(ws)
    with core.tx(c):
        t=core.now();c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,created_by,created_at) VALUES(?,?,?,?,?,?,?)',(ws,name,1,1,'',req['user']['id'],t));cid=c.execute('SELECT last_insert_rowid() n').fetchone()['n'];c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,req['user']['id'],t));c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,other,t))
    c.close();return resp({'channel_id':cid})
@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'):core.fail(400,'multipart required')
    try: form=await req.post()
    except Exception: core.fail(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField):core.fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760:return resp({'error':'file too large'},413)
    c=core.db(); t=core.now()
    with core.tx(c):
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?,?)',(req['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),data,None,None,t))
        fid=c.execute('SELECT last_insert_rowid() n').fetchone()['n']
    import os
    os.makedirs('/app/data/files',exist_ok=True)
    open('/app/data/files/'+str(fid),'wb').write(data)
    r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone();c.close();return resp({'file':core.file_obj(r)},201)
def file_allowed(c,r,uid):
    if r['uploader_id']==uid:return True
    if r['message_id'] is None:return False
    m=c.execute('SELECT * FROM messages WHERE id=?',(r['message_id'],)).fetchone()
    if not m or m['deleted']:return False
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    return core.can_access(c,ch,uid)
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    c=core.db();r=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r:return c.close() or resp({'error':'not found'},404)
    if not file_allowed(c,r,req['user']['id']):c.close();return resp({'error':'forbidden'},403)
    out={'file':core.file_obj(r)};c.close();return resp(out)
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    c=core.db();r=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r:return c.close() or resp({'error':'not found'},404)
    if not file_allowed(c,r,req['user']['id']):c.close();return resp({'error':'forbidden'},403)
    data=r['data'];ctype=r['content_type'];filename=r['filename'];c.close()
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in filename)
    return web.Response(body=data,headers={'Content-Type':ctype,'Content-Disposition':'attachment; filename="'+name+'"'})

def group_obj(c,r):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]}
def group_input(c,w,x,partial=False):
    h=x.get('handle') if not partial else None
    if not partial and (not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here')):core.fail(400,'invalid handle')
    n=x.get('name',None)
    if n is not None and (not isinstance(n,str) or not n.strip() or len(n)>80):core.fail(400,'invalid name')
    ids=x.get('user_ids',None)
    if ids is not None:
        if not isinstance(ids,list):core.fail(400,'invalid users')
        seen=set()
        for v in ids:
            i=core.as_id(v)
            if i is None or i in seen or not c.execute('SELECT 1 FROM users WHERE id=?',(i,)).fetchone():core.fail(400,'invalid users')
            seen.add(i)
    return h,(n if n is not None else None),ids
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    if not core.role_of(c,w['id'],req['user']['id']):return resp({'error':'forbidden'},403)
    out=[group_obj(c,r) for r in c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],))]
    c.close();return resp({'groups':out})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    if not core.role_of(c,w['id'],req['user']['id']):return resp({'error':'forbidden'},403)
    x=await body(req);h,n,ids=group_input(c,w,x); n=h if n is None else n
    if c.execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone():return resp({'error':'duplicate'},409)
    with core.tx(c):
        c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,n,req['user']['id'],core.now()));gid=c.execute('SELECT last_insert_rowid() n').fetchone()['n']
        for i in (ids or []):c.execute('INSERT INTO group_members VALUES(?,?)',(gid,i))
    r=c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone();o=group_obj(c,r);c.close();return resp({'group':o},201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:return resp({'error':'not found'},404)
    if req['user']['id']!=r['created_by'] and req['user']['id']!=w['owner_id']:return resp({'error':'forbidden'},403)
    x=await body(req); n=x.get('name',None); ids=x.get('user_ids',None)
    if n is not None and (not isinstance(n,str) or not n.strip() or len(n)>80):core.fail(400,'invalid name')
    if ids is not None:
        if not isinstance(ids,list):core.fail(400,'invalid users')
        seen=set()
        for v in ids:
            i=core.as_id(v)
            if i is None or i in seen or not c.execute('SELECT 1 FROM users WHERE id=?',(i,)).fetchone():core.fail(400,'invalid users')
            seen.add(i)
    with core.tx(c):
        if n is not None:c.execute('UPDATE groups SET name=? WHERE id=?',(n,r['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for i in ids:c.execute('INSERT INTO group_members VALUES(?,?)',(r['id'],i))
    r=c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone();o=group_obj(c,r);c.close();return resp({'group':o})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:c.close();return resp({'deleted':True})
    if req['user']['id']!=r['created_by'] and req['user']['id']!=w['owner_id']:return resp({'error':'forbidden'},403)
    with core.tx(c):c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],));c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    c.close();return resp({'deleted':True})

def inv_obj(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    if w['owner_id']!=req['user']['id']:return resp({'error':'forbidden'},403)
    x=await body(req);target=core.as_id(x.get('new_owner_id'))
    if target is None:core.fail(400,'invalid owner')
    m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not m or m['role']!='admin':core.fail(400,'target must be admin')
    with core.tx(c):
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],w['owner_id']))
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone();m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone();u=core.user_by_id(c,target);c.close()
    return resp({'workspace':core.ws_obj(w),'member':{'user_id':target,'role':m['role'],'username':u['username'],'display_name':u['display_name'],'user':core.user_obj(u)}})
@routes.post('/api/workspaces/{slug}/invitations')
async def create_inv(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    if core.role_of(c,w['id'],req['user']['id']) not in ('owner','admin'):return resp({'error':'forbidden'},403)
    x=await body(req);mu=x.get('max_uses');ex=x.get('expires_in_seconds')
    if mu is None:mu=1
    if not isinstance(mu,int) or isinstance(mu,bool) or mu<1:core.fail(400,'invalid max_uses')
    if ex is not None and (not isinstance(ex,int) or isinstance(ex,bool)):core.fail(400,'invalid expiry')
    iid=x.get('invited_user_id');un=x.get('invited_username')
    if iid is not None and core.as_id(iid) is None:core.fail(400,'invalid user')
    if un is not None and not isinstance(un,str):core.fail(400,'invalid username')
    a=core.user_by_id(c,core.as_id(iid)) if iid is not None else None;b=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not a:return resp({'error':'not found'},404)
    if un is not None and not b:return resp({'error':'not found'},404)
    if a and b and a['id']!=b['id']:core.fail(400,'different users')
    target=a['id'] if a else (b['id'] if b else None)
    if target is not None:mu=1
    created=core.now(); exp=None
    if ex is not None:exp=(datetime.now(timezone.utc)+timedelta(seconds=ex)).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8)
    with core.tx(c):c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],target,mu,0,exp,created))
    r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close();return resp({'invitation':inv_obj(r)},201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_inv(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    if core.role_of(c,w['id'],req['user']['id']) not in ('owner','admin'):return resp({'error':'forbidden'},403)
    import time
    rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses',(w['id'],)).fetchall()
    rows=[r for r in rows if not r['expires_at'] or datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp()>time.time()]
    c.close();return resp({'invitations':[inv_obj(r) for r in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_inv(req):
    c=core.db();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:return resp({'error':'not found'},404)
    if core.role_of(c,w['id'],req['user']['id']) not in ('owner','admin'):return resp({'error':'forbidden'},403)
    r=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r:return resp({'error':'not found'},404)
    with core.tx(c):c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    c.close();return resp({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept_inv(req):
    import time
    c=core.db();r=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] and datetime.fromisoformat(r['expires_at'].replace('Z','+00:00')).timestamp()<=time.time()):return resp({'error':'not found'},404)
    if r['invited_user_id'] is not None and r['invited_user_id']!=req['user']['id']:return resp({'error':'forbidden'},403)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone();m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],req['user']['id'])).fetchone()
    if not m:
        with core.tx(c):
            if c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(r['code'],)).rowcount==0:return resp({'error':'not found'},404)
            c.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],req['user']['id'],'member',core.now()))
        m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],req['user']['id'])).fetchone()
    u=core.user_by_id(c,req['user']['id']);c.close();return resp({'workspace':core.ws_obj(w),'member':{'user_id':m['user_id'],'role':m['role'],'username':u['username'],'display_name':u['display_name'],'user':core.user_obj(u)}})
app=web.Application(middlewares=[mw],client_max_size=67108864);app.add_routes(routes)
async def fan():
    c0=core.db(); seq=c0.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']; c0.close()
    while True:
        try:
            c=core.db(); rows=c.execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(seq,)).fetchall()
            for r in rows:
                seq=r['seq']
                for ws,chans in list(subscriptions.items()):
                    if (r['channel_id']==0 or r['channel_id'] in chans) and not ws.closed and (r['channel_id']==0 or r['event_id']>ws_positions.get(ws,{}).get(r['channel_id'],0)):
                        try:
                            await ws.send_str(r['payload']); ws_positions[ws][r['channel_id']]=r['event_id']
                        except Exception: pass
            c.close()
        except Exception: pass
        await asyncio.sleep(.05)
async def startup(a):
    a['fan_task']=asyncio.create_task(fan())
app.on_startup.append(startup)
async def main():
    runner=web.AppRunner(app)
    await runner.setup()
    site=web.TCPSite(runner,'127.0.0.1',PORT)
    await site.start()
    await asyncio.Event().wait()
if __name__=='__main__':
    asyncio.run(main())

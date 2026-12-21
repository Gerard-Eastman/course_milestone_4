import asyncio, json, os, traceback, secrets
from aiohttp import web, WSMsgType
import core
import api_workspaces, api_channels, api_messages, api_features, api_static, notify
NODE_ID=int(os.environ.get('NODE_ID','0'))
PORT=int(os.environ.get('PORT','8000'))
routes=web.RouteTableDef()
def response(obj,status=200):
    return web.json_response(obj,status=status)
def auth_user(request):
    h=request.headers.get('Authorization','')
    token=''
    if h.lower().startswith('bearer '): token=h[7:].strip()
    if not token: token=request.query.get('token','')
    if not token: core.fail(401,'authentication required')
    r=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
    if not r: core.fail(401,'invalid token')
    return r
@web.middleware
async def mw(request,handler):
    try:
        if request.path.startswith('/api/') and request.path not in ('/api/health','/api/auth/register','/api/auth/login') and request.path!='/api/ws':
            request['user']=auth_user(request)
        result=await handler(request)
        return result
    except core.Failure as e:
        return response({'error':e.msg},e.status)
    except web.HTTPException as e:
        return response({'error':e.reason},e.status)
    except Exception as e:
        traceback.print_exc()
        return response({'error':'internal: '+repr(e)},500)
@routes.get('/api/health')
async def health(request): return response({'status':'ok','node_id':NODE_ID})
@routes.post('/api/auth/register')
async def register(request):
    b=core.parse_body(await request.read())
    username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not __import__('re').fullmatch(r'[A-Za-z0-9_]{1,64}',username) or not isinstance(password,str) or len(password)<8: core.fail(400,'invalid registration')
    display=b.get('display_name',username)
    if not isinstance(display,str): core.fail(400,'invalid display_name')
    salt,ph=core.hashpw(password)
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(username,display,salt,ph))
            uid=cur.lastrowid
            tok=secrets.token_urlsafe(24)
            c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(tok,uid))
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    except __import__('sqlite3').IntegrityError: core.fail(409,'username already exists')
    return response({'user':core.user_obj(u),'token':tok},201)
@routes.post('/api/auth/login')
async def login(request):
    b=core.parse_body(await request.read())
    username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not isinstance(password,str): core.fail(400,'invalid credentials')
    u=core.db().execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
    if not u or not __import__('hmac').compare_digest(core.hashpw(password,u['password_salt'])[1],u['password_hash']): core.fail(401,'invalid credentials')
    tok=secrets.token_urlsafe(24)
    with core.tx() as c:c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(tok,u['id']))
    return response({'user':core.user_obj(u),'token':tok})
@routes.get('/api/auth/me')
async def me(request): return response({'user':core.user_obj(request['user'])})
@routes.get('/')
async def index(request):
    path='/app/static/index.html'
    if os.path.exists(path): return web.Response(text=open(path).read(),content_type='text/html')
    return web.Response(text='<html><body><h1>Huddle</h1></body></html>',content_type='text/html')
WAKE=asyncio.Event()
core.ON_COMMIT.extend([WAKE.set,notify.publish])
WS_CLIENTS={}
ALL=[]
async def ws_tail():
    pos=core.db().execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        try:
            rows=core.db().execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            for row in rows:
                pos=row['seq']
                frame=json.loads(row['payload'])
                if row['channel_id']==0:
                    for state in list(ALL):
                        await state['queue'].put(frame)
                    continue
                for state in list(WS_CLIENTS.values()):
                    if row['channel_id'] in state['channels'] and row['event_id']>state['channels'][row['channel_id']]:
                        state['channels'][row['channel_id']]=row['event_id']
                        await state['queue'].put(frame)
        except Exception:
            pass
        try: await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear()
async def ws_handler(request):
    try: u=auth_user(request)
    except core.Failure as e: return response({'error':e.msg},e.status)
    ws=web.WebSocketResponse()
    conn_id=f'{NODE_ID}:{id(ws)}'
    c0=core.db()
    c0.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,u['id'],NODE_ID))
    await ws.prepare(request)
    state={'user':u,'queue':asyncio.Queue(),'channels':{},'conn_id':conn_id}
    WS_CLIENTS[id(ws)]=state
    ALL.append(state)
    async def writer():
        while True:
            frame=await state['queue'].get()
            await ws.send_str(json.dumps(frame,separators=(',',':')))
    wt=asyncio.create_task(writer())
    async def error(text,cid=None):
        f={'type':'error','error':text}
        if cid is not None:f['channel_id']=cid
        await state['queue'].put(f)
    try:
        async for incoming in ws:
            if incoming.type!=WSMsgType.TEXT: continue
            try: d=json.loads(incoming.data)
            except Exception:
                await error('invalid JSON'); continue
            if not isinstance(d,dict) or d.get('type') not in ('subscribe','resume'):
                await error('unknown type',core.as_id(d.get('channel_id')) if isinstance(d,dict) else None); continue
            cid=core.as_id(d.get('channel_id'))
            if cid is None:
                await error('missing or invalid channel_id'); continue
            c=core.db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:
                await error('unknown channel',cid); continue
            if not core.can_access(c,ch,u['id']) and (ch['is_private'] or ch['is_dm']):
                await error('forbidden',cid); continue
            if d['type']=='subscribe':
                h=core.head(c,cid)
                if cid not in state['channels']: state['channels'][cid]=h
                await state['queue'].put({'type':'subscribed','channel_id':cid,'head_event_id':h})
            else:
                since=d.get('since_event_id')
                if not core.is_int(since):
                    await error('invalid since_event_id',cid); continue
                h=core.head(c,cid)
                earliest=max(1,h-999)
                state['channels'][cid]=h
                if since+1<earliest:
                    await state['queue'].put({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                    since=earliest-1
                rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
                for row in rows: await state['queue'].put(json.loads(row['payload']))
                await state['queue'].put({'type':'resumed','channel_id':cid,'head_event_id':h})
    finally:
        WS_CLIENTS.pop(id(ws),None)
        ALL.remove(state) if state in ALL else None
        try: core.db().execute('DELETE FROM presence WHERE conn_id=?',(state['conn_id'],))
        except Exception: pass
        wt.cancel()
    return ws
app=web.Application(middlewares=[mw],client_max_size=67108864)
app.add_routes(routes)
app.add_routes(api_workspaces.routes)
app.add_routes(api_channels.routes)
app.add_routes(api_messages.routes)
app.add_routes(api_features.routes)
app.add_routes(api_static.routes)
app.router.add_get('/api/ws',ws_handler)
async def start_tail(app):
    app['tail_task']=asyncio.create_task(ws_tail())
    app['notify_tasks']=notify.start(WAKE.set)
async def stop_tail(app):
    app['tail_task'].cancel()
    for task in app.get('notify_tasks',[]): task.cancel()
app.on_startup.append(start_tail)
app.on_cleanup.append(stop_tail)
if __name__=='__main__':
    web.run_app(app,host='127.0.0.1',port=PORT,handle_signals=False)

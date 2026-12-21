import os, json, asyncio, traceback, hashlib, secrets, re, sqlite3
from aiohttp import web, WSMsgType
import core
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
routes=web.RouteTableDef()
def j(data,status=200): return web.json_response(data,status=status)
def token_user(req):
    h=req.headers.get('Authorization','')
    if not h.lower().startswith('bearer '): core.fail(401,'authentication required')
    tok=h[7:].strip()
    if not tok: core.fail(401,'authentication required')
    r=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone()
    if not r: core.fail(401,'invalid token')
    return r
@web.middleware
async def mw(req,handler):
    try:
        if req.path.startswith('/api/') and req.path not in ('/api/health','/api/auth/register','/api/auth/login') and req.path!='/api/ws':
            req['user']=token_user(req)
        return await handler(req)
    except core.AppError as e: return j({'error':e.msg},e.status)
    except sqlite3.IntegrityError: return j({'error':'conflict'},409)
    except web.HTTPException as e: return j({'error':e.reason},e.status)
    except Exception as e:
        traceback.print_exc()
        return j({'error':'internal: '+repr(e)},500)
@routes.get('/api/health')
async def health(req): return j({'status':'ok','node_id':NODE_ID})
@routes.post('/api/auth/register')
async def register(req):
    b=core.parse_body(await req.read()); username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',username) or not isinstance(password,str) or len(password)<8: core.fail(400,'invalid registration')
    display=b.get('display_name',username)
    if not isinstance(display,str): core.fail(400,'invalid display_name')
    salt=secrets.token_bytes(16); ph=hashlib.pbkdf2_hmac('sha256',password.encode(),salt,120000)
    with core.tx() as c:
        try: c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(username,display, salt,ph))
        except Exception as e: raise
        uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; tok=secrets.token_urlsafe(24)
        c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(tok,uid))
        u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    return j({'user':core.user_obj(u),'token':tok},201)
@routes.post('/api/auth/login')
async def login(req):
    b=core.parse_body(await req.read()); username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not isinstance(password,str): core.fail(400,'invalid login')
    u=core.db().execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
    if not u or not secrets.compare_digest(hashlib.pbkdf2_hmac('sha256',password.encode(),u['password_salt'],120000),u['password_hash']): core.fail(401,'invalid credentials')
    tok=secrets.token_urlsafe(24)
    with core.tx() as c: c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(tok,u['id']))
    return j({'user':core.user_obj(u),'token':tok})
@routes.get('/api/auth/me')
async def me(req): return j({'user':core.user_obj(req['user'])})
@routes.get('/static/{name:.*}')
async def static_file(req):
    name=req.match_info['name']
    if '/' in name or name.startswith('.') or not name: return j({'error':'not found'},404)
    path='/app/static/'+name
    if not os.path.isfile(path): return j({'error':'not found'},404)
    return web.Response(body=open(path,'rb').read(),content_type={'html':'text/html','css':'text/css','js':'application/javascript'}.get(name.rsplit('.',1)[-1],'application/octet-stream'),headers={'Cache-Control':'no-store'})
@routes.get('/')
async def index(req):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='Huddle',content_type='text/html')
_clients={}
async def tail_loop():
    pos=core.db().execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        rows=core.db().execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
        for e in rows:
            pos=e['seq']
            try:
                rr,ww=await asyncio.open_connection('127.0.0.1',6379)
                payload=str(NODE_ID).encode()
                ww.write(b'*3\r\n$7\r\nPUBLISH\r\n$6\r\nhuddle\r\n$'+str(len(payload)).encode()+b'\r\n'+payload+b'\r\n'); await ww.drain()
                ww.close()
            except Exception: pass
            for state in list(_clients.values()):
                if e['channel_id']==0:
                    await state['q'].put(e['payload'])
                elif e['channel_id'] in state['subs'] and state['subs'][e['channel_id']] < e['event_id']:
                    state['subs'][e['channel_id']]=e['event_id']
                    await state['q'].put(e['payload'])
        await asyncio.sleep(.05)
@routes.get('/api/ws')
async def ws_handler(req):
    tok=req.query.get('token','')
    if tok.lower().startswith('bearer '): tok=tok[7:].strip()
    r=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone()
    if not r: return j({'error':'invalid token'},401)
    ws=web.WebSocketResponse(); await ws.prepare(req)
    conn_id=str(NODE_ID)+':'+str(id(ws))
    try:
        with core.tx() as x: x.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,r['id'],NODE_ID))
    except Exception: pass
    state={'q':asyncio.Queue(),'subs':{}}
    _clients[id(ws)]=state
    async def writer():
        while True:
            x=await state['q'].get()
            await ws.send_str(x)
    wt=asyncio.create_task(writer())
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            try:
                x=json.loads(msg.data)
                typ=x.get('type'); cid=core.as_id(x.get('channel_id'))
                if typ not in ('subscribe','resume') or cid is None: raise ValueError('invalid frame')
                c=core.get_channel(cid)
                cc=core.get_channel(cid)
                if cc['is_private'] and not core.is_ch_member(r['id'],cid): raise PermissionError('forbidden')
                if typ=='subscribe':
                    h=core.head(cid)
                    if cid not in state['subs']: state['subs'][cid]=h
                    await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':h})
                else:
                    since=x.get('since_event_id')
                    if not core.is_int(since): raise ValueError('invalid since_event_id')
                    h=core.head(cid); earliest=max(1,h-999)
                    state['subs'][cid]=h
                    if since+1<earliest: await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                    for e in core.db().execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,max(since,earliest-1))):
                        await ws.send_str(e['payload'])
                    await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':h})
            except PermissionError:
                await ws.send_json({'type':'error','error':'forbidden','channel_id':cid})
            except Exception as e:
                await ws.send_json({'type':'error','error':str(e),**({'channel_id':cid} if 'cid' in locals() and cid is not None else {})})
    finally:
        _clients.pop(id(ws),None)
        try:
            with core.tx() as x: x.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        except Exception: pass
        wt.cancel()
    return ws

async def redis_presence():
    while True:
        try:
            r,w=await asyncio.open_connection('127.0.0.1',6379)
            w.write(b'*2\r\n$9\r\nSUBSCRIBE\r\n$6\r\nhuddle\r\n'); await w.drain()
            while not w.is_closing():
                data=await r.read(4096)
                if not data: break
        except Exception:
            await asyncio.sleep(.5)
        finally:
            try: w.close()
            except Exception: pass
async def start_tail(app):
    app['tail_task']=asyncio.create_task(tail_loop())
    app['redis_task']=asyncio.create_task(redis_presence())
async def stop_tail(app):
    t=app.get('tail_task')
    rt=app.get('redis_task')
    if rt: rt.cancel()
    if t:
        t.cancel()
        try: await t
        except asyncio.CancelledError: pass
app=web.Application(middlewares=[mw],client_max_size=67108864); app.add_routes(routes)
app.on_startup.append(start_tail)
app.on_cleanup.append(stop_tail)
for mod in ('api_auth','api_workspaces','api_channels','api_messages','api_features','api_static'):
    try:
        m=__import__(mod); app.add_routes(m.routes)
    except ImportError: pass
if __name__=='__main__':
    core.db().executescript(open('/app/schema.sql').read())
    web.run_app(app,host='127.0.0.1',port=PORT,handle_signals=False)

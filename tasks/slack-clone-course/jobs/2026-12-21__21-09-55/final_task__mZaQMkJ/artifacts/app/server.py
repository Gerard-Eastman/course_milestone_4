import os,sys,json,asyncio,sqlite3,traceback
from aiohttp import web,WSMsgType
import core
import notify
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
sockets={}; ALL=set(); WAKE=asyncio.Event()
async def mw(app,handler):
    async def x(request):
        try:
            if request.path.startswith('/api/') and request.path not in ('/api/health','/api/auth/register','/api/auth/login'):
                tok=request.headers.get('Authorization','')
                if tok.lower().startswith('bearer '): tok=tok[7:].strip()
                elif request.path=='/api/ws': tok=request.query.get('token','')
                else: tok=''
                if not tok: raise core.Failure(401,'unauthorized')
                u=core.CONN.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(tok,)).fetchone()
                if not u: raise core.Failure(401,'unauthorized')
                request['user']=u
            return await handler(request)
        except core.Failure as e: return web.json_response({'error':e.msg},status=e.status)
        except sqlite3.IntegrityError: return web.json_response({'error':'conflict'},status=409)
        except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
        except Exception as e:
            traceback.print_exc()
            return web.json_response({'error':'internal: '+repr(e)},status=500)
    return x
async def health(request): return web.json_response({'status':'ok','node_id':NODE_ID})
async def index(request):
    p='/app/static/index.html'
    if os.path.exists(p): return web.FileResponse(p,headers={'Content-Type':'text/html'})
    return web.Response(text='Huddle',content_type='text/html')
def ws_access(uid,cid):
    c=core.get_channel(cid)
    return core.can_reach(c,uid)
async def ws_handler(request):
    state={'user':request['user']['id'],'channels':{}}
    conn_id=str(NODE_ID)+':'+str(id(request))
    state['conn_id']=conn_id
    core.CONN.execute('insert or replace into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,state['user'],NODE_ID))
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    sockets[ws]=state
    ALL.add(ws)
    async def send_error(text,cid=None):
        d={'type':'error','error':text}
        if cid is not None:d['channel_id']=cid
        await ws.send_json(d)
    try:
        async for msg in ws:
            if msg.type==WSMsgType.TEXT:
                try:
                    d=json.loads(msg.data)
                    if not isinstance(d,dict): raise ValueError('invalid json')
                    typ=d.get('type'); cid=core.as_id(d.get('channel_id'))
                    if typ not in ('subscribe','resume'): await send_error('unknown type',cid); continue
                    if cid is None: await send_error('invalid channel_id',cid); continue
                    try:
                        core.get_channel(cid)
                        if not ws_access(state['user'],cid): raise core.Failure(403,'forbidden')
                    except Exception as e:
                        await send_error(str(e),cid); continue
                    if typ=='subscribe':
                        h=core.head(cid)
                        if cid not in state['channels']: state['channels'][cid]=h
                        await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':h})
                    else:
                        since=d.get('since_event_id')
                        if not core.is_int(since): await send_error('invalid since_event_id',cid); continue
                        h=core.head(cid); earliest=max(1,h-999)
                        state['channels'][cid]=h
                        if since+1<earliest: await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                        start=max(since+1,earliest)
                        rows=core.CONN.execute('select payload from events where channel_id=? and event_id>=? and event_id<=? order by event_id',(cid,start,h)).fetchall()
                        for r in rows: await ws.send_str(r['payload'])
                        await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':h})
                except Exception as e:
                    await send_error(str(e))
            elif msg.type==WSMsgType.ERROR: break
    finally:
        sockets.pop(ws,None)
        ALL.discard(ws)
        try: core.CONN.execute('delete from presence where conn_id=?',(state.get('conn_id'),))
        except Exception: pass
    return ws
async def tail_loop(app):
    pos=core.CONN.execute('select coalesce(max(seq),0) n from events').fetchone()['n']
    while True:
        try:
            rows=core.CONN.execute('select * from events where seq>? order by seq',(pos,)).fetchall()
            for r in rows:
                pos=r['seq']; frame=json.loads(r['payload']); cid=int(r['channel_id'])
                if cid==0:
                    for ws in list(ALL):
                        try: await ws.send_str(r['payload'])
                        except Exception: ALL.discard(ws)
                    continue
                for ws,st in list(sockets.items()):
                    if cid not in st['channels'] or frame['event_id']<=st['channels'][cid]: continue
                    try:
                        await ws.send_str(r['payload']); st['channels'][cid]=frame['event_id']
                    except Exception: sockets.pop(ws,None)
        except Exception: pass
        try: await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear()
async def startup(app):
    core.CONN.executescript(open('/app/schema.sql').read())
    core.ON_COMMIT.extend([WAKE.set,notify.publish])
    app['notify']=notify.start(WAKE.set)
    app['tail']=asyncio.create_task(tail_loop(app))
async def cleanup(app):
    app['tail'].cancel()
    for t in app.get('notify',()): t.cancel()
app=web.Application(middlewares=[mw],client_max_size=67108864)
app.router.add_get('/api/health',health); app.router.add_get('/',index); app.router.add_get('/api/ws',ws_handler)
for modname in ('api_auth','api_workspaces','api_channels','api_messages','api_features','api_static'):
    try:
        mod=__import__(modname); app.add_routes(mod.routes)
    except ImportError: pass
app.on_startup.append(startup); app.on_cleanup.append(cleanup)
web.run_app(app,host='127.0.0.1',port=PORT)

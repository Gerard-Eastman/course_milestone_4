import os, sys, json, asyncio, traceback
from aiohttp import web, WSMsgType
import core, notify
NODE_ID=int(os.environ.get('NODE_ID','0'))
WAKE=asyncio.Event()
PORT=int(os.environ.get('PORT','8000'))
routes=web.RouteTableDef()
@routes.get('/api/health')
async def health(request):
    return web.json_response({'status':'ok','node_id':NODE_ID})
@routes.get('/')
async def index(request):
    path='/app/static/index.html'
    if not os.path.exists(path):
        return web.Response(text='Huddle',content_type='text/html')
    return web.Response(text=open(path).read(),content_type='text/html')
def token_user(request):
    value=request.headers.get('Authorization','')
    if value.lower().startswith('bearer '):
        token=value[7:].strip()
        if token:
            row=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
            if row: return row
    token=request.query.get('token','')
    if token:
        row=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
        if row: return row
    return None
PUBLIC=('/api/health','/api/auth/register','/api/auth/login')
@web.middleware
async def mw(request,handler):
    try:
        if request.path.startswith('/api/') and request.path not in PUBLIC and request.path!='/api/ws':
            user=token_user(request)
            if not user: return web.json_response({'error':'unauthorized'},status=401)
            request['user']=user
        response=await handler(request)
        return response
    except core.APIError as e:
        if request.path.startswith('/api/'): return web.json_response({'error':e.msg},status=e.status)
        raise
    except web.HTTPException as e:
        if request.path.startswith('/api/'):
            try: body=json.loads(e.text) if e.text else {'error':e.reason}
            except Exception: body={'error':e.reason}
            return web.json_response(body,status=e.status)
        raise
    except Exception as e:
        traceback.print_exc()
        if request.path.startswith('/api/'): return web.json_response({'error':'internal: '+repr(e)},status=500)
        raise
@routes.get('/api/ws')
async def ws_handler(request):
    user=token_user(request)
    if not user: return web.json_response({'error':'unauthorized'},status=401)
    conn_id=f'{NODE_ID}:{id(request)}'
    core.db().execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,user['id'],NODE_ID))
    ws=web.WebSocketResponse(autoping=True)
    await ws.prepare(request)
    positions={}
    active=set()
    global_pos=core.db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0').fetchone()['n']
    send_lock=asyncio.Lock()
    async def send(frame):
        async with send_lock:
            if not ws.closed: await ws.send_str(json.dumps(frame,separators=(',',':')))
    async def deliver():
        nonlocal global_pos
        while not ws.closed:
            try:
                grows=core.db().execute('SELECT event_id,payload FROM events WHERE channel_id=0 AND event_id>? ORDER BY event_id',(global_pos,)).fetchall()
                for row in grows:
                    await send(json.loads(row['payload']))
                    global_pos=int(row['event_id'])
                for cid in list(active):
                    pos=positions.get(cid,0)
                    rows=core.db().execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id LIMIT 200',(cid,pos)).fetchall()
                    for row in rows:
                        frame=json.loads(row['payload'])
                        await send(frame)
                        positions[cid]=int(row['event_id'])
                await asyncio.sleep(.05)
            except (asyncio.CancelledError,ConnectionResetError): return
            except Exception:
                await asyncio.sleep(.1)
    poll=asyncio.create_task(deliver())
    def error(text,cid=None):
        x={'type':'error','error':text}
        if cid is not None: x['channel_id']=cid
        return x
    try:
        async for msg in ws:
            if msg.type==WSMsgType.TEXT:
                try: data=json.loads(msg.data)
                except Exception:
                    await send(error('invalid JSON')); continue
                if not isinstance(data,dict):
                    await send(error('invalid JSON')); continue
                typ=data.get('type')
                if typ not in ('subscribe','resume'):
                    await send(error('unknown type')); continue
                cid=core.as_id(data.get('channel_id'))
                if cid is None:
                    await send(error('invalid channel_id')); continue
                ch=core.db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
                if not ch:
                    await send(error('unknown channel',cid)); continue
                if ch['is_dm']:
                    allowed=core.is_ch_member(user['id'],cid)
                else:
                    allowed=core.is_ch_member(user['id'],cid) or (not ch['is_private'])
                if not allowed:
                    await send(error('forbidden',cid)); continue
                if typ=='subscribe':
                    head=core.head(cid)
                    if cid not in positions: positions[cid]=head
                    active.add(cid)
                    await send({'type':'subscribed','channel_id':cid,'head_event_id':head})
                else:
                    k=data.get('since_event_id')
                    if not core.is_int(k):
                        await send(error('invalid since_event_id',cid)); continue
                    head=core.head(cid)
                    earliest=max(1,head-999)
                    if k+1<earliest:
                        await send({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                        k=earliest-1
                    rows=core.db().execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,k)).fetchall()
                    positions[cid]=head
                    active.add(cid)
                    for row in rows: await send(json.loads(row['payload']))
                    await send({'type':'resumed','channel_id':cid,'head_event_id':head})
            elif msg.type in (WSMsgType.CLOSE,WSMsgType.ERROR): break
    finally:
        core.db().execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        poll.cancel()
        try: await poll
        except asyncio.CancelledError: pass
    return ws

async def startup(app):
    notify.start(WAKE)
    core.ON_COMMIT.append(notify.publish)
    app['notify_started']=True

def make_app():
    app=web.Application(middlewares=[mw],client_max_size=67108864)
    app.on_startup.append(startup)
    app.add_routes(routes)
    for name in ('api_auth','api_workspaces','api_channels','api_messages','api_features','api_static'):
        try:
            mod=__import__(name)
            if hasattr(mod,'routes'): app.add_routes(mod.routes)
        except ModuleNotFoundError: pass
    return app
if __name__=='__main__':
    web.run_app(make_app(),host='127.0.0.1',port=PORT)

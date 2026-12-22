import os,sys,json,traceback,asyncio
from aiohttp import web
from core import db,token_user,ApiError,head,can_access,can_reach,ON_COMMIT
from api_auth import routes as auth_routes
from api_workspaces import routes as workspace_routes
from api_channels import routes as channel_routes
from api_messages import routes as message_routes
from api_features import routes as feature_routes
from api_static import routes as static_routes
import notify

NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))

@web.middleware
async def mw(request,handler):
    try:
        public=(request.path=='/api/health' or request.path in ('/api/auth/register','/api/auth/login'))
        if request.path.startswith('/api/') and not public:
            raw=request.headers.get('Authorization','')
            if request.path == '/api/ws' and not raw:
                q=request.query.get('token','')
                raw='Bearer '+q if q else ''
            if not raw.lower().startswith('bearer ') or not raw[7:]:
                return web.json_response({'error':'unauthorized'},status=401)
            c=db(); u=token_user(c,raw[7:]); c.close()
            if not u: return web.json_response({'error':'unauthorized'},status=401)
            request['user']=u
        return await handler(request)
    except ApiError as e:
        return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e:
        return web.json_response({'error':e.reason or 'error'},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)

async def health(request):
    return web.json_response({'status':'ok','node_id':NODE_ID})

SOCKETS=[]
WAKE=asyncio.Event()

async def tail_loop():
    c=db()
    row=c.execute('SELECT COALESCE(MAX(seq),0) x FROM events').fetchone()
    pos=int(row['x'])
    c.close()
    while True:
        try:
            c=db()
            rows=c.execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq LIMIT 200',(pos,)).fetchall()
            c.close()
            if not rows:
                try: await asyncio.wait_for(WAKE.wait(),0.1)
                except asyncio.TimeoutError: pass
                WAKE.clear()
                continue
            for row in rows:
                pos=int(row['seq'])
                dead=[]
                for client in list(SOCKETS):
                    if int(row['channel_id'])==0:
                        try: client['queue'].put_nowait(json.loads(row['payload']))
                        except Exception: dead.append(client)
                    elif client['channels'].get(int(row['channel_id'])) is not None and client['channels'][int(row['channel_id'])] < int(row['event_id']):
                        try:
                            client['queue'].put_nowait(json.loads(row['payload']))
                            client['channels'][int(row['channel_id'])]=int(row['event_id'])
                        except Exception:
                            dead.append(client)
                for client in dead:
                    if client in SOCKETS: SOCKETS.remove(client)
        except Exception:
            await asyncio.sleep(.1)

async def _ws_writer(ws,q):
    while not ws.closed:
        frame=await q.get()
        await ws.send_json(frame)

async def ws_handler(request):
    ws=web.WebSocketResponse()
    c=db()
    conn_id=f'{NODE_ID}:{id(ws)}'
    c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,request['user']['id'],NODE_ID))
    await ws.prepare(request)
    client={'ws':ws,'queue':asyncio.Queue(),'channels':{},'conn_id':conn_id}
    SOCKETS.append(client)
    writer=asyncio.create_task(_ws_writer(ws,client['queue']))
    try:
        async for msg in ws:
            if msg.type!=web.WSMsgType.TEXT:
                if msg.type in (web.WSMsgType.CLOSE,web.WSMsgType.ERROR): break
                continue
            try: data=json.loads(msg.data)
            except Exception:
                await client['queue'].put({'type':'error','error':'invalid JSON'}); continue
            if not isinstance(data,dict) or data.get('type') not in ('subscribe','resume'):
                await client['queue'].put({'type':'error','error':'invalid type'}); continue
            cid=data.get('channel_id')
            numeric=(isinstance(cid,int) and not isinstance(cid,bool)) or (isinstance(cid,str) and cid.isdigit())
            if numeric: cid=int(cid)
            if not numeric:
                e={'type':'error','error':'invalid channel_id'}
                await client['queue'].put(e); continue
            r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not r:
                await client['queue'].put({'type':'error','error':'channel not found','channel_id':cid}); continue
            allowed=can_reach(c,r,request['user']['id'])
            if not allowed:
                await client['queue'].put({'type':'error','error':'forbidden','channel_id':cid}); continue
            if data['type']=='subscribe':
                h=head(c,cid)
                if cid not in client['channels']: client['channels'][cid]=h
                await client['queue'].put({'type':'subscribed','channel_id':cid,'head_event_id':h})
            else:
                since=data.get('since_event_id')
                if not isinstance(since,int) or isinstance(since,bool):
                    await client['queue'].put({'type':'error','error':'invalid since_event_id','channel_id':cid}); continue
                rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? ORDER BY event_id',(cid,)).fetchall()
                h=int(rows[-1]['event_id']) if rows else 0
                earliest=max(1,h-999)
                client['channels'][cid]=h
                if since+1<earliest:
                    await client['queue'].put({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                    replay=[x for x in rows if int(x['event_id'])>=earliest]
                else: replay=[x for x in rows if int(x['event_id'])>since]
                for x in replay: await client['queue'].put(json.loads(x['payload']))
                await client['queue'].put({'type':'resumed','channel_id':cid,'head_event_id':h})
    finally:
        if client in SOCKETS: SOCKETS.remove(client)
        writer.cancel()
        try: c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        except Exception: pass
        c.close()
    return ws

async def index(request):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='Huddle',content_type='text/html')

async def notfound(request):
    if request.path.startswith('/api/'): return web.json_response({'error':'not found'},status=404)
    return await index(request)

async def startup(app):
    c=db()
    c.execute('DELETE FROM presence WHERE node_id=?',(NODE_ID,))
    c.close()
    ON_COMMIT.append(WAKE.set)
    ON_COMMIT.append(notify.publish)
    app['notify_tasks']=notify.start(WAKE.set)
    app['tail_task']=asyncio.create_task(tail_loop())

async def cleanup(app):
    task=app.get('tail_task')
    if task:
        task.cancel()

app=web.Application(middlewares=[mw],client_max_size=67108864)
app.on_startup.append(startup)
app.on_cleanup.append(cleanup)
app.add_routes(auth_routes)
app.add_routes(workspace_routes)
app.add_routes(channel_routes)
app.add_routes(message_routes)
app.add_routes(feature_routes)
app.add_routes(static_routes)
app.router.add_get('/api/health',health)
app.router.add_get('/api/ws',ws_handler)
app.router.add_get('/',index)
app.router.add_route('*','/{tail:.*}',notfound)

if __name__=='__main__':
    web.run_app(app,host='127.0.0.1',port=PORT)

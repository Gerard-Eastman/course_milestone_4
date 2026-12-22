import os, json, asyncio, traceback, sqlite3
from aiohttp import web
import core
from core import db, ApiError

WS_CLIENTS={}
WS_COUNTER=0
EVENT_POS=0
REDIS_PUB=None
from api_auth import routes as auth_routes
from api_workspaces import routes as workspace_routes
from api_channels import routes as channel_routes
from api_messages import routes as message_routes
from api_features import routes as feature_routes
from api_profiles import routes as profile_routes
from api_files import routes as file_routes
from api_static import routes as static_routes

PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
@web.middleware
async def mw(request,handler):
    try:
        if request.path.startswith('/api/') and request.path not in PUBLIC and request.path!='/api/ws':
            h=request.headers.get('Authorization','')
            token=h[7:] if len(h)>=7 and h[:7].lower()=='bearer ' else request.query.get('token','')
            if not token: raise ApiError(401,'authentication required')
            r=db.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
            if not r: raise ApiError(401,'authentication required')
            request['user']=r
        return await handler(request)
    except ApiError as e:
        return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e:
        return web.json_response({'error':e.reason or 'error'},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)

async def health(request):
    return web.json_response({'status':'ok','node_id':int(os.getenv('NODE_ID','0'))})
async def index(request):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
async def ws(request):
    if 'user' not in request:
        token=request.query.get('token',''); r=db.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
        if not r: return web.json_response({'error':'authentication required'},status=401)
        request['user']=r
    global WS_COUNTER
    WS_COUNTER += 1
    conn_id=str(os.getenv('NODE_ID','0'))+':'+str(WS_COUNTER)
    db.execute('create table if not exists presence (conn_id text primary key,user_id integer,node_id integer)')
    db.execute('insert or replace into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,request['user']['id'],int(os.getenv('NODE_ID','0'))))
    w=web.WebSocketResponse(); await w.prepare(request)
    WS_CLIENTS[w]={'user_id':request['user']['id'],'channels':set(),'sent':{},'conn_id':conn_id}
    try:
      async for msg in w:
        if msg.type==web.WSMsgType.TEXT:
            try: data=json.loads(msg.data)
            except Exception:
                await w.send_json({'type':'error','error':'invalid JSON'})
                continue
            if not isinstance(data,dict):
                await w.send_json({'type':'error','error':'invalid frame'})
                continue
            kind=data.get('type'); cid=core.as_id(data.get('channel_id'))
            if kind not in ('subscribe','resume') or cid is None:
                await w.send_json({'type':'error','error':'invalid frame','channel_id':cid} if cid is not None else {'type':'error','error':'invalid frame'})
                continue
            try:
                ch=core.get_channel(cid)
            except core.ApiError as e:
                await w.send_json({'type':'error','error':e.msg,'channel_id':cid})
                continue
            allowed=core.can_access(request['user']['id'],cid) or (not ch['is_private'] and not ch['is_dm'])
            if not allowed:
                await w.send_json({'type':'error','error':'forbidden','channel_id':cid})
                continue
            if kind=='subscribe':
                already=cid in WS_CLIENTS[w].get('channels',set())
                WS_CLIENTS[w]['channels'].add(cid)
                current_head=core.head(cid)
                if not already:
                    WS_CLIENTS[w].setdefault('sent',{})[cid]=current_head
                await w.send_json({'type':'subscribed','channel_id':cid,'head_event_id':current_head})
            else:
                since=data.get('since_event_id')
                if isinstance(since,bool) or not isinstance(since,int):
                    await w.send_json({'type':'error','error':'invalid since_event_id','channel_id':cid})
                    continue
                if since < 0:
                    await w.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':1})
                    since=0
                rows=core.db.execute('select payload,event_id from events where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall()
                for row in rows:
                    await w.send_str(row['payload'])
                    WS_CLIENTS[w].setdefault('sent',{})[cid]=row['event_id']
                WS_CLIENTS[w]['channels'].add(cid)
                await w.send_json({'type':'resumed','channel_id':cid,'head_event_id':core.head(cid)})
    finally:
      WS_CLIENTS.pop(w,None)
      db.execute('delete from presence where conn_id=?',(conn_id,))
    return w

async def redis_subscriber():
    while True:
        try:
            r,w=await asyncio.open_connection('127.0.0.1',6379)
            w.write(b'*2\\r\\n$9\\r\\nSUBSCRIBE\\r\\n$6\\r\\nhuddle\\r\\n'); await w.drain()
            while await r.read(4096): pass
        except Exception:
            await asyncio.sleep(0.5)

async def redis_publish(value):
    global REDIS_PUB
    try:
        if REDIS_PUB is None or REDIS_PUB.is_closing():
            _,REDIS_PUB=await asyncio.open_connection('127.0.0.1',6379)
        v=str(value).encode()
        REDIS_PUB.write(b'*3\\r\\n$7\\r\\nPUBLISH\\r\\n$6\\r\\nhuddle\\r\\n$'+str(len(v)).encode()+b'\\r\\n'+v+b'\\r\\n')
        await REDIS_PUB.drain()
    except Exception:
        REDIS_PUB=None

async def event_tailer(app):
    global EVENT_POS
    EVENT_POS=db.execute('select coalesce(max(seq),0) from events').fetchone()[0]
    while True:
        await asyncio.sleep(0.05)
        rows=db.execute('select seq,channel_id,event_id,payload from events where seq>? order by seq',(EVENT_POS,)).fetchall()
        for row in rows:
            EVENT_POS=row['seq']
            await redis_publish(os.getenv('NODE_ID','0'))
            dead=[]
            for sock,info in list(WS_CLIENTS.items()):
                cid=row['channel_id']
                if cid != 0 and cid not in info.get('channels',set()):
                    continue
                if cid != 0 and row['event_id'] <= info.get('sent',{}).get(cid,0):
                    continue
                try:
                    await sock.send_str(row['payload'])
                    if cid != 0: info.setdefault('sent',{})[cid]=row['event_id']
                except Exception:
                    dead.append(sock)
            for sock in dead: WS_CLIENTS.pop(sock,None)

async def startup(app):
    app['event_task']=asyncio.create_task(event_tailer(app))
    app['redis_task']=asyncio.create_task(redis_subscriber())
async def cleanup(app):
    app['event_task'].cancel()
    app['redis_task'].cancel()

app=web.Application(middlewares=[mw], client_max_size=67108864)
app.on_startup.append(startup)
app.on_cleanup.append(cleanup)
app.router.add_get('/api/health',health)
app.router.add_get('/',index)
app.router.add_get('/api/ws',ws)
app.add_routes(auth_routes)
app.add_routes(workspace_routes)
app.add_routes(channel_routes)
app.add_routes(message_routes)
app.add_routes(feature_routes)
app.add_routes(profile_routes)
app.add_routes(file_routes)
app.add_routes(static_routes)
if __name__=='__main__':
    port=int(os.getenv('PORT','8000'))
    web.run_app(app,host='127.0.0.1',port=port)

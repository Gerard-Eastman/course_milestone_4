import os, json, traceback, asyncio
from aiohttp import web
from core import token_user, Failure, ON_COMMIT
import api_auth, api_workspaces, api_channels, api_messages, api_features, api_static
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000')); WS_COUNTER=0; ALL=set(); WAKE=asyncio.Event()
PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
@web.middleware
async def mw(request,handler):
    try:
        if request.path.startswith('/api/') and request.path not in PUBLIC:
            token=None
            h=request.headers.get('Authorization','')
            if h.lower().startswith('bearer '): token=h[7:].strip()
            if request.path=='/api/ws': token=request.query.get('token')
            u=token_user(token)
            if not u: return web.json_response({'error':'unauthorized'},status=401)
            request['user']=u
        if request.can_read_body and not request.content_type.lower().startswith('multipart/'): request['raw_body']=await request.read()
        return await handler(request)
    except Failure as e: return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
async def health(request): return web.json_response({'status':'ok','node_id':NODE_ID})
async def ws_handler(request):
    global WS_COUNTER
    uid=request['user']['id']
    WS_COUNTER+=1
    conn_id=str(NODE_ID)+':'+str(WS_COUNTER)
    c=__import__('core').db()
    c.execute('insert or replace into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,uid,NODE_ID)); c.close()
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    ALL.add(ws)
    c=__import__('core').db(); global_pos=c.execute('select coalesce(max(seq),0) n from events where channel_id=0').fetchone()['n']; c.close()
    positions={}
    channels={}
    queue=asyncio.Queue()
    async def sender():
        while True:
            frame=await queue.get()
            if frame is None: return
            await ws.send_str(frame)
    async def tail():
        while not ws.closed:
            try:
                nonlocal global_pos
                c=__import__('core').db()
                grows=c.execute('select seq,payload from events where channel_id=0 and seq>? order by seq',(global_pos,)).fetchall()
                global_pos=max([global_pos]+[x['seq'] for x in grows])
                c.close()
                for row in grows: await queue.put(row['payload'])
                for cid,pos in list(positions.items()):
                    c=__import__('core').db()
                    rows=c.execute('select event_id,payload from events where channel_id=? and event_id>? order by event_id',(cid,pos)).fetchall()
                    c.close()
                    for row in rows:
                        if row['event_id']>positions.get(cid,0):
                            positions[cid]=row['event_id']
                            await queue.put(row['payload'])
            except Exception:
                pass
            try:
                await asyncio.wait_for(WAKE.wait(),0.1)
            except asyncio.TimeoutError:
                pass
            WAKE.clear()
    send_task=asyncio.create_task(sender())
    tail_task=asyncio.create_task(tail())
    async def error(text,cid=None):
        x={'type':'error','error':text}
        if cid is not None: x['channel_id']=cid
        await queue.put(json.dumps(x,separators=(',',':')))
    try:
        async for msg in ws:
            if msg.type!=web.WSMsgType.TEXT: continue
            try: d=json.loads(msg.data)
            except Exception:
                await error('invalid json'); continue
            typ=d.get('type'); raw=d.get('channel_id')
            cid=__import__('core').as_id(raw) if raw is not None else None
            if typ not in ('subscribe','resume'):
                await error('unknown type',cid); continue
            if cid is None:
                await error('missing or invalid channel_id'); continue
            try:
                ch=__import__('core').get_channel(cid)
            except Exception:
                await error('unknown channel',cid); continue
            allowed=__import__('core').can_reach(ch,uid)
            if not allowed:
                await error('forbidden',cid); continue
            c=__import__('core').db()
            h=c.execute('select coalesce(max(event_id),0) h from events where channel_id=?',(cid,)).fetchone()['h']
            if typ=='subscribe':
                if cid not in positions: positions[cid]=h
                channels[cid]=True
                await queue.put(json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':h},separators=(',',':')))
            else:
                k=d.get('since_event_id')
                if not isinstance(k,int) or isinstance(k,bool):
                    c.close(); await error('invalid since_event_id',cid); continue
                earliest=max(1,h-999)
                if k+1<earliest:
                    await queue.put(json.dumps({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest},separators=(',',':')))
                    k=earliest-1
                rows=c.execute('select payload,event_id from events where channel_id=? and event_id>? order by event_id',(cid,k)).fetchall()
                c.close()
                positions[cid]=h
                channels[cid]=True
                for row in rows: await queue.put(row['payload'])
                await queue.put(json.dumps({'type':'resumed','channel_id':cid,'head_event_id':h},separators=(',',':')))
            if typ=='subscribe': c.close()
    finally:
        ALL.discard(ws)
        c=__import__('core').db(); c.execute('delete from presence where conn_id=?',(conn_id,)); c.close()
        tail_task.cancel(); send_task.cancel()
        await asyncio.gather(tail_task,send_task,return_exceptions=True)
    return ws

async def index(request):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
async def notfound(request): return web.json_response({'error':'not found'},status=404)
app=web.Application(middlewares=[mw],client_max_size=67108864); app.add_routes(api_auth.routes); app.add_routes(api_workspaces.routes); app.add_routes(api_channels.routes); app.add_routes(api_messages.routes); app.add_routes(api_features.routes); app.add_routes(api_static.routes); app.router.add_get('/api/health',health); app.router.add_get('/api/ws',ws_handler); app.router.add_get('/',index); app.router.add_route('*','/{tail:.*}',notfound)
async def startup(app):
    import notify
    ON_COMMIT.append(WAKE.set); ON_COMMIT.append(notify.publish); notify.start(WAKE.set)
app.on_startup.append(startup)
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=PORT,access_log=None)

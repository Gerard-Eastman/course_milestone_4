import os,json,asyncio,traceback,sqlite3
from aiohttp import web,WSMsgType
import core,notify,api_auth,api_workspaces,api_channels,api_messages,api_features,api_static
NODE=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
routes=web.RouteTableDef()
sockets=[]
WAKE=asyncio.Event()
ALL=[]
@routes.get('/api/health')
async def health(request): return web.json_response({'status':'ok','node_id':NODE})
async def index(request):
    try:
        with open('/app/static/index.html') as f: body=f.read()
    except: body='<html><body><h1>Huddle</h1></body></html>'
    return web.Response(text=body,content_type='text/html')
def ws_user(token):
    if token.lower().startswith('bearer '):token=token[7:].strip()
    return core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
def public_or_access(uid,cid):
    c=core.get_channel(cid)
    if c['is_dm']: return core.is_ch_member(uid,cid)
    if core.is_ch_member(uid,cid): return True
    if core.role_of(uid,c['workspace_id'])=='guest': return False
    w=core.db().execute('SELECT join_mode FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    return bool(w and w['join_mode']=='open' and not c['is_private'])
async def ws_error(ws,text,cid=None):
    x={'type':'error','error':text}
    if isinstance(cid,int):x['channel_id']=cid
    await ws.send_json(x)
@routes.get('/api/ws')
async def ws_handler(request):
    u=ws_user(request.query.get('token',''))
    if not u:return web.json_response({'error':'unauthorized'},status=401)
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    conn_id=f'{NODE}:{id(ws)}'
    with core.tx() as c: c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,u['id'],NODE))
    q=asyncio.Queue(); state={}; sockets.append((ws,u['id'],q,state)); ALL.append((ws,u['id'],q,state))
    async def writer():
        while True:
            x=await q.get()
            if x is None: break
            await ws.send_json(x)
    wt=asyncio.create_task(writer())
    try:
        async for m in ws:
            if m.type!=WSMsgType.TEXT: continue
            try:x=json.loads(m.data)
            except: await ws_error(ws,'invalid JSON');continue
            if not isinstance(x,dict):await ws_error(ws,'invalid frame');continue
            typ=x.get('type'); cid=core.as_id(x.get('channel_id'))
            if typ not in ('subscribe','resume'):
                await ws_error(ws,'unknown type',cid);continue
            if cid is None:await ws_error(ws,'invalid channel_id');continue
            try:c=core.get_channel(cid)
            except core.Err:await ws_error(ws,'unknown channel',cid);continue
            if not public_or_access(u['id'],cid):await ws_error(ws,'forbidden',cid);continue
            if typ=='subscribe':
                h=core.head(cid)
                if cid not in state:state[cid]=h
                await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':h})
            else:
                since=x.get('since_event_id')
                if not core.is_int(since):await ws_error(ws,'invalid since_event_id',cid);continue
                h=core.head(cid); earliest=max(1,h-999)
                state[cid]=h
                if since+1<earliest:await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                start=max(since+1,earliest)
                rows=core.db().execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>=? AND event_id<=? ORDER BY event_id',(cid,start,h)).fetchall()
                for r in rows:
                    frame=json.loads(r['payload'])
                    await ws.send_json(frame)
                await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':h})
    finally:
        sockets[:]=[item for item in sockets if item[0] is not ws]; ALL[:]=[item for item in ALL if item[0] is not ws]
        with core.tx() as c: c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        await q.put(None);await wt
    return ws
async def tail_loop():
    pos=core.db().execute('SELECT COALESCE(MAX(seq),0) x FROM events').fetchone()['x']
    while True:
        try:
            rows=core.db().execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            for r in rows:
                pos=r['seq']; frame=json.loads(r['payload'])
                for ws,uid,q,state in list(ALL):
                    if r['channel_id']==0:
                        q.put_nowait(frame)
                    elif r['channel_id'] in state and state[r['channel_id']]<r['event_id']:
                        state[r['channel_id']]=r['event_id'];q.put_nowait(frame)
        except Exception: pass
        try: await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear()
@web.middleware
async def mw(request,handler):
    if request.path.startswith('/api/') and request.path not in ('/api/health','/api/auth/register','/api/auth/login','/api/ws'):
        h=request.headers.get('Authorization','')
        if not h or len(h.split())!=2 or h.split()[0].lower()!='bearer':return web.json_response({'error':'unauthorized'},status=401)
        r=ws_user(h.split()[1])
        if not r:return web.json_response({'error':'unauthorized'},status=401)
        request['user']=r
    try:return await handler(request)
    except core.Err as e:return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e:return web.json_response({'error':e.reason},status=e.status)
    except sqlite3.IntegrityError:return web.json_response({'error':'conflict'},status=409)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
async def on_start(app):
    app['tail']=asyncio.create_task(tail_loop()); app['notify']=notify.start(WAKE.set); core.ON_COMMIT.extend([WAKE.set,notify.publish])
async def on_stop(app):app['tail'].cancel()
async def init():
    app=web.Application(middlewares=[mw],client_max_size=67108864);app.on_startup.append(on_start);app.on_cleanup.append(on_stop)
    app.add_routes(api_auth.routes);app.add_routes(api_workspaces.routes);app.add_routes(api_channels.routes);app.add_routes(api_messages.routes);app.add_routes(api_features.routes);app.add_routes(api_static.routes);app.add_routes(routes);app.router.add_get('/',index)
    return app
if __name__=='__main__':web.run_app(init(),host='127.0.0.1',port=PORT,access_log=None)

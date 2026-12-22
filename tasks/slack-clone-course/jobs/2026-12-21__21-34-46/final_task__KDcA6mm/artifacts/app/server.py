import os, asyncio, json, traceback, secrets
from aiohttp import web, WSMsgType
from core import db, can_access, can_reach, head, ON_COMMIT
from api_auth import routes as auth_routes
from api_workspaces import routes as workspace_routes
from api_channels import routes as channel_routes
from api_messages import routes as message_routes
from api_features import routes as feature_routes
from api_static import routes as static_routes
import notify
NODE=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
clients={}; ALL=set(); WAKE=asyncio.Event()
async def mw(app,handler):
    async def f(request):
        try:
            if request.path.startswith('/api/') and request.path not in PUBLIC:
                raw=request.headers.get('Authorization','')
                if request.path=='/api/ws' and request.query.get('token'): raw='Bearer '+request.query['token']
                if not raw.lower().startswith('bearer ') or not raw[7:]:
                    raise web.HTTPUnauthorized(text='{"error":"unauthorized"}',content_type='application/json')
                c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(raw[7:],)).fetchone(); c.close()
                if not r: raise web.HTTPUnauthorized(text='{"error":"unauthorized"}',content_type='application/json')
                request['user']=r
            return await handler(request)
        except web.HTTPException as e:
            if request.path.startswith('/api/') and e.content_type!='application/json':
                return web.json_response({'error':e.reason},status=e.status)
            raise
        except ValueError as e:
            return web.json_response({'error':str(e)},status=400)
        except Exception as e:
            traceback.print_exc()
            return web.json_response({'error':'internal: '+repr(e)},status=500)
    return f
async def health(request): return web.json_response({'status':'ok','node_id':NODE})
async def ws_handler(request):
    conn_id=str(NODE)+':'+secrets.token_hex(12)
    pc=db()
    try:
        pc.execute('DELETE FROM presence WHERE node_id=?',(NODE,))
        pc.execute('INSERT INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,request['user']['id'],NODE))
    finally: pc.close()
    ws=web.WebSocketResponse(); await ws.prepare(request)
    q=asyncio.Queue(); state={'q':q,'subs':{},'user':request['user']['id']}; clients[ws]=state; ALL.add(ws)
    async def writer():
        while True:
            x=await q.get()
            if x is None: return
            await ws.send_str(json.dumps(x,separators=(',',':')))
    wt=asyncio.create_task(writer())
    async def error(msg,ch=None):
        x={'type':'error','error':msg}
        if ch is not None:x['channel_id']=ch
        await q.put(x)
    try:
        async for m in ws:
            if m.type==WSMsgType.TEXT:
                try: x=json.loads(m.data)
                except Exception: await error('invalid json'); continue
                if not isinstance(x,dict): await error('invalid json'); continue
                typ=x.get('type'); raw=x.get('channel_id')
                if typ not in ('subscribe','resume'):
                    await error('unknown type',raw if isinstance(raw,int) and not isinstance(raw,bool) else None); continue
                if isinstance(raw,str) and raw.isdigit(): raw=int(raw)
                if not isinstance(raw,int) or isinstance(raw,bool):
                    await error('invalid channel_id'); continue
                c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(raw,)).fetchone()
                if not ch: c.close(); await error('unknown channel',raw); continue
                allowed=can_reach(c,ch,state['user'])
                if not allowed: c.close(); await error('forbidden',raw); continue
                if typ=='subscribe':
                    h=head(c,raw); state['subs'].setdefault(raw,h)
                    c.close(); await q.put({'type':'subscribed','channel_id':raw,'head_event_id':h})
                else:
                    since=x.get('since_event_id')
                    if not isinstance(since,int) or isinstance(since,bool):
                        c.close(); await error('invalid since_event_id',raw); continue
                    h=head(c,raw); earliest=max(1,h-999)
                    state['subs'][raw]=h
                    rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(raw,max(since,earliest-1))).fetchall()
                    if since+1<earliest: await q.put({'type':'resume.gap','channel_id':raw,'earliest_event_id':earliest})
                    for z in rows: await q.put(json.loads(z[0]))
                    c.close(); await q.put({'type':'resumed','channel_id':raw,'head_event_id':h})
            elif m.type in (WSMsgType.CLOSE,WSMsgType.ERROR): break
    finally:
        clients.pop(ws,None); ALL.discard(ws)
        pc=db(); pc.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,)); pc.close()
        await q.put(None); wt.cancel()
    return ws
async def tail_loop():
    c=db(); pos=c.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]; c.close()
    while True:
        try:
            c=db(); rows=c.execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall(); c.close()
            for r in rows:
                pos=r['seq']; frame=json.loads(r['payload'])
                for st in list(clients.values()):
                    if r['channel_id']==0:
                        await st['q'].put(frame)
                    elif r['channel_id'] in st['subs'] and r['event_id']>st['subs'][r['channel_id']]:
                        st['subs'][r['channel_id']]=r['event_id']; await st['q'].put(frame)
            try: await asyncio.wait_for(WAKE.wait(),0.1)
            except asyncio.TimeoutError: pass
            WAKE.clear()
        except Exception:
            await asyncio.sleep(.1)
async def init(app):
    c=db()
    for line in open('/app/schema.sql').read().split(';'):
        if line.strip(): c.execute(line)
    c.close(); notify.start(WAKE.set); app['tail']=asyncio.create_task(tail_loop())
async def cleanup(app): app['tail'].cancel()
def index(request):
    p='/app/static/index.html'
    return web.Response(text=open(p).read() if os.path.exists(p) else 'Huddle',content_type='text/html')
def make():
    ON_COMMIT.extend([WAKE.set,notify.publish])
    app=web.Application(middlewares=[mw],client_max_size=67108864); app.on_startup.append(init); app.on_cleanup.append(cleanup)
    app.router.add_get('/api/health',health); app.router.add_get('/api/ws',ws_handler); app.router.add_get('/',index)
    app.add_routes(auth_routes); app.add_routes(workspace_routes); app.add_routes(channel_routes); app.add_routes(message_routes); app.add_routes(feature_routes); app.add_routes(static_routes)
    return app
if __name__=='__main__': web.run_app(make(),host='127.0.0.1',port=PORT,access_log=None)

import os, json, asyncio, sqlite3, traceback, secrets
from aiohttp import web
from core import db, user_by_id, APIError, need_access
try:
    import api_auth
    import api_workspaces
    import api_channels
    import api_messages
    import api_features
    import api_static
except ImportError:
    api_auth=None
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
routes=web.RouteTableDef()
@routes.get('/api/health')
async def health(req): return web.json_response({'status':'ok','node_id':NODE_ID})
@routes.get('/')
async def index(req):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
async def mw(app,handler):
    async def middleware(req):
        if req.path.startswith('/api/') and req.path not in ['/api/health','/api/auth/register','/api/auth/login']:
            token=req.headers.get('Authorization','')
            if not token:
                q=req.query.get('token','')
                token='Bearer '+q if q else ''
            if not token.lower().startswith('bearer ') or not token[7:]:
                return web.json_response({'error':'unauthorized'},status=401)
            r=db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token[7:],)).fetchone()
            if not r:return web.json_response({'error':'unauthorized'},status=401)
            req['user']=r
        try:return await handler(req)
        except APIError as e:
            if req.path.startswith('/api/'): return web.json_response({'error':e.msg},status=e.status)
            raise
        except web.HTTPException as e:
            if req.path.startswith('/api/'): return web.json_response({'error':e.reason or 'error'},status=e.status)
            raise
        except Exception as e:
            traceback.print_exc()
            if req.path.startswith('/api/'): return web.json_response({'error':'internal: '+repr(e)},status=500)
            raise
    return middleware
async def ws_handler(req):
    if 'user' not in req:
        return web.json_response({'error':'unauthorized'},status=401)
    ws=web.WebSocketResponse()
    conn_id=str(NODE_ID)+':'+secrets.token_hex(8)
    db().execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,req['user']['id'],NODE_ID))
    await ws.prepare(req)
    subs={}
    async def receive():
        try:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    continue
                try: x=json.loads(msg.data)
                except Exception: continue
                typ=x.get('type'); cid=x.get('channel_id')
                if typ in ('subscribe','resume') and isinstance(cid,int):
                    try: need_access(req['user']['id'],cid)
                    except Exception:
                        await ws.send_json({'type':'error','error':'forbidden','channel_id':cid}); continue
                    if typ=='resume':
                        since=x.get('since_event_id',0)
                        if not isinstance(since,int): since=0
                        rows=db().execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
                        for row in rows:
                            try: await ws.send_str(row['payload'])
                            except Exception: return
                        head=db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
                        await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
                        subs[cid]=head
                    else:
                        head=db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
                        subs[cid]=head
                        await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
        except Exception:
            pass
    task=asyncio.create_task(receive())
    try:
        global_last=0
        while not ws.closed:
            await asyncio.sleep(0.05)
            grows=db().execute('SELECT event_id,payload FROM events WHERE channel_id=0 AND event_id>? ORDER BY event_id',(global_last,)).fetchall()
            for row in grows:
                try: await ws.send_str(row['payload'])
                except Exception: return ws
                global_last=row['event_id']
            for cid,last in list(subs.items()):
                rows=db().execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
                for row in rows:
                    try: await ws.send_str(row['payload'])
                    except Exception: return ws
                    subs[cid]=row['event_id']
    finally:
        task.cancel()
        db().execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
    return ws

def make_app():
    app=web.Application(middlewares=[mw], client_max_size=67108864)
    app.add_routes(routes)
    app.add_routes(api_auth.routes)
    app.add_routes(api_workspaces.routes)
    app.add_routes(api_channels.routes)
    app.add_routes(api_messages.routes)
    app.add_routes(api_features.routes)
    app.add_routes(api_static.routes)
    app.router.add_get('/api/ws',ws_handler)
    return app
if __name__=='__main__':
    web.run_app(make_app(),host='127.0.0.1',port=PORT)

import os,sys,json,traceback,asyncio
from aiohttp import web
import core,sqlite3
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
routes=web.RouteTableDef()
@routes.get('/api/health')
async def health(request): return web.json_response({'status':'ok','node_id':NODE_ID})
@routes.get('/api/ws')
async def ws_handler(request):
    ws=web.WebSocketResponse(); await ws.prepare(request)
    def fresh_rows(sql,args=()):
        c=sqlite3.connect(core.DB); c.row_factory=sqlite3.Row
        try: return c.execute(sql,args).fetchall()
        finally: c.close()
    def fresh_head(cid):
        r=fresh_rows('SELECT COALESCE(MAX(event_id),0) x FROM events WHERE channel_id=?',(cid,)); return int(r[0]['x'])
    subs={}; sent={}
    async def poll():
        while not ws.closed:
            for cid,since in list(sent.items()):
                rows=fresh_rows('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since))
                for row in rows:
                    try: await ws.send_json(json.loads(row['payload']))
                    except: return
                    sent[cid]=json.loads(row['payload'])['event_id']
            await asyncio.sleep(.05)
    task=asyncio.create_task(poll())
    try:
        async for msg in ws:
            if msg.type!=web.WSMsgType.TEXT: break
            try: d=json.loads(msg.data); typ=d.get('type'); cid=core.as_id(d.get('channel_id'))
            except: continue
            if typ=='subscribe' and cid:
                if not core.can_access(request['user']['id'],cid): continue
                sent[cid]=0
                for row in fresh_rows('SELECT payload FROM events WHERE channel_id=? ORDER BY event_id',(cid,)):
                    await ws.send_json(json.loads(row['payload']))
                    sent[cid]=json.loads(row['payload'])['event_id']
                await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':fresh_head(cid)})
            elif typ=='resume' and cid:
                if not core.can_access(request['user']['id'],cid): continue
                since=core.as_id(d.get('since_event_id')) or 0; earliest=(fresh_rows('SELECT MIN(event_id) x FROM events WHERE channel_id=?',(cid,))[0]['x'] or 0)
                if earliest and since<earliest-1: await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                for row in fresh_rows('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)): await ws.send_json(json.loads(row['payload']))
                sent[cid]=fresh_head(cid); await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':sent[cid]})
    finally: task.cancel()
    return ws
@routes.get('/static/{name}')
async def static_file(request):
    name=request.match_info['name']
    if '/' in name or name.startswith('.'): raise web.HTTPNotFound()
    path='/app/static/'+name
    if not os.path.isfile(path): raise web.HTTPNotFound()
    return web.FileResponse(path,headers={'Cache-Control':'no-store'})
@routes.get('/')
async def index(request):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='Huddle',content_type='text/html')
@web.middleware
async def mw(request,handler):
    try:
        if request.path.startswith('/api/') and request.path!='/api/health' and request.path not in ('/api/auth/register','/api/auth/login'):
            h=request.headers.get('Authorization','')
            token=h[7:] if h[:7].lower()=='bearer ' else request.query.get('token','')
            r=core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
            if not r: return web.json_response({'error':'unauthorized'},status=401)
            request['user']=r
        return await handler(request)
    except ValueError as e:
        if len(e.args)==2 and isinstance(e.args[0],int): return web.json_response({'error':str(e.args[1])},status=e.args[0])
        return web.json_response({'error':str(e)},status=400)
    except web.HTTPException as e:
        return web.json_response({'error':e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
import api_auth, api_workspaces, api_channels, api_messages, api_users, api_extra, api_groups
app=web.Application(middlewares=[mw],client_max_size=20*1024*1024); app.add_routes(routes); app.add_routes(api_auth.routes); app.add_routes(api_workspaces.routes); app.add_routes(api_channels.routes); app.add_routes(api_messages.routes); app.add_routes(api_users.routes); app.add_routes(api_extra.routes); app.add_routes(api_groups.routes)
if __name__=='__main__':
    web.run_app(app,host='127.0.0.1',port=PORT,handle_signals=False)

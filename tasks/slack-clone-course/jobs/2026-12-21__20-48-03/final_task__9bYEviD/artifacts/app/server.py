import os,sys,json,traceback,asyncio,sqlite3
from aiohttp import web
from core import *
from api_auth import routes as auth_routes
from api_workspaces import routes as workspace_routes
from api_channels import routes as channel_routes
from api_messages import routes as message_routes
from api_features import routes as feature_routes
NODE=int(os.getenv('NODE_ID','0')); PORT=int(os.getenv('PORT','8000'))
app=web.Application(client_max_size=67108864); app['db']=db(); app['sockets']=[]; app['conn_counter']=0
@web.middleware
async def mw(req,handler):
    public = req.path=='/' or req.path.startswith('/static/') or req.path=='/api/health' or req.path.startswith('/api/auth/register') or req.path.startswith('/api/auth/login')
    if public:
        try: return await handler(req)
        except Failure as e: return web.json_response({'error':e.msg},status=e.status)
        except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
        except Exception as e:
            traceback.print_exc()
            return web.json_response({'error':'internal: '+repr(e)},status=500)
    if req.path.startswith('/api/ws'):
        tok=req.query.get('token')
    else:
        h=req.headers.get('Authorization',''); parts=h.split(' ',1); tok=parts[1] if len(parts)==2 and parts[0].lower()=='bearer' and parts[1] else None
    if not tok: return web.json_response({'error':'unauthorized'},status=401)
    r=app['db'].execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone()
    if not r: return web.json_response({'error':'unauthorized'},status=401)
    req['user']=r
    try: return await handler(req)
    except Failure as e: return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
app.middlewares.append(mw)
async def health(req): return web.json_response({'status':'ok','node_id':NODE})
async def ws(req):
    w=web.WebSocketResponse()
    await w.prepare(req)
    app['conn_counter']+=1
    conn_id=str(NODE)+':'+str(app['conn_counter'])
    app['db'].execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,req['user']['id'],NODE))
    subs={}
    app['sockets'].append((w,subs))
    async def error(msg,cid=None):
        x={'type':'error','error':msg}
        if cid is not None: x['channel_id']=cid
        await w.send_json(x)
    try:
        async for m in w:
            if m.type!=web.WSMsgType.TEXT:
                continue
            try:
                x=json.loads(m.data)
            except Exception:
                await error('invalid JSON')
                continue
            if not isinstance(x,dict):
                await error('invalid frame')
                continue
            typ=x.get('type'); cid=as_id(x.get('channel_id'))
            if typ not in ('subscribe','resume') or cid is None:
                await error('invalid websocket frame',cid)
                continue
            ch=app['db'].execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:
                await error('channel not found',cid)
                continue
            if not can_reach(app['db'],req['user']['id'],ch):
                await error('forbidden',cid)
                continue
            if typ=='subscribe':
                subs[cid]=0
                await w.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head(app['db'],cid)})
            else:
                since=x.get('since_event_id')
                if not is_int(since):
                    await error('invalid since_event_id',cid)
                    continue
                if since<0:
                    await w.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':1})
                    since=0
                current=head(app['db'],cid)
                subs[cid]=current
                rows=app['db'].execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? AND event_id<=? ORDER BY event_id',(cid,since,current)).fetchall()
                for row in rows:
                    await w.send_str(row['payload'])
                await w.send_json({'type':'resumed','channel_id':cid,'head_event_id':current})
    finally:
        app['db'].execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        try: app['sockets'].remove((w,subs))
        except ValueError: pass
    return w
async def event_tailer():
    pos=app['db'].execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    while True:
        try:
            rows=app['db'].execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            for r in rows:
                pos=r['seq']
                for w,subs in list(app['sockets']):
                    if r['channel_id']==0:
                        try:
                            await w.send_str(r['payload'])
                        except Exception: pass
                    elif r['channel_id'] in subs and r['event_id']>subs[r['channel_id']]:
                        try:
                            await w.send_str(r['payload'])
                            subs[r['channel_id']]=r['event_id']
                        except Exception: pass
        except Exception: pass
        await asyncio.sleep(.05)
async def index(req):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='Huddle')
async def static_file(req):
    name=req.match_info.get('name','')
    path=os.path.abspath(os.path.join('/app/static',name))
    if not path.startswith('/app/static/') or not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path,headers={'Cache-Control':'no-store'})
app.router.add_get('/api/health',health); app.router.add_get('/api/ws',ws); app.router.add_get('/',index); app.router.add_get('/static/{name:.*}',static_file)
app.router.add_routes(auth_routes); app.router.add_routes(workspace_routes); app.router.add_routes(channel_routes); app.router.add_routes(message_routes); app.router.add_routes(feature_routes)
async def init():
    app['db'].executescript(open('/app/schema.sql').read()); app['db'].execute('CREATE TABLE IF NOT EXISTS file_attachments (file_id INTEGER UNIQUE NOT NULL, message_id INTEGER NOT NULL)'); app['db'].execute('CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER, handle TEXT, name TEXT, created_by INTEGER, created_at TEXT, UNIQUE(workspace_id,handle))'); app['db'].execute('CREATE TABLE IF NOT EXISTS group_members (group_id INTEGER, user_id INTEGER, PRIMARY KEY(group_id,user_id))'); app['db'].execute('CREATE TABLE IF NOT EXISTS presence (conn_id TEXT PRIMARY KEY, user_id INTEGER, node_id INTEGER)'); asyncio.create_task(event_tailer())
    return app
web.run_app(init(),host='127.0.0.1',port=PORT)

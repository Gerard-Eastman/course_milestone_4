import os,sys,json,asyncio,traceback
from aiohttp import web
import core
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
sockets=set(); ALL=set(); subscriptions={}; sent_events={}
def resp(x,status=200): return web.json_response(x,status=status)
def token_user(request):
 h=request.headers.get('Authorization','')
 if h.lower().startswith('bearer '):
  t=h[7:].strip()
 else:
  t=request.query.get('token','').strip()
 if not t: return None
 return core.db().execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
@web.middleware
async def mw(request,handler):
 try:
  if request.path.startswith('/api/') and request.path not in ('/api/health','/api/auth/register','/api/auth/login'):
   u=token_user(request)
   if u is None: return resp({'error':'unauthorized'},401)
   request['user']=u
  return await handler(request)
 except core.Failure as e: return resp({'error':e.msg},e.status)
 except web.HTTPException as e:
  return resp({'error':e.reason},e.status)
 except Exception as e:
  traceback.print_exc()
  return resp({'error':'internal: '+repr(e)},500)
async def health(request): return resp({'status':'ok','node_id':NODE_ID})
async def static_file(request):
 name=request.match_info['name']
 if not __import__('re').fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',name): raise web.HTTPNotFound()
 p='/app/static/'+name
 if not os.path.isfile(p): raise web.HTTPNotFound()
 ct={'css':'text/css; charset=utf-8','js':'application/javascript; charset=utf-8','html':'text/html; charset=utf-8'}.get(name.rsplit('.',1)[-1],'application/octet-stream')
 return web.Response(body=open(p,'rb').read(),content_type=None,headers={'Content-Type':ct,'Cache-Control':'no-store'})
async def index(request):
 p='/app/static/index.html'
 if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
 return web.Response(text='<!doctype html><html><body><h1>Huddle</h1></body></html>',content_type='text/html')
def _ws_allow(uid,cid):
 c=core.get_channel(cid)
 if core.can_access(uid,cid): return c
 w=core.db().execute('SELECT join_mode FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
 if c['is_private'] or c['is_dm'] or not w or w['join_mode']!='open': core.fail(403,'forbidden')
 return c
async def ws_handler(request):
 u=request.get('user')
 if u is None:
  u=token_user(request)
  if u is None: return resp({'error':'unauthorized'},401)
 ws=web.WebSocketResponse(); await ws.prepare(request); sockets.add(ws); ALL.add(ws)
 conn_id=str(NODE_ID)+':'+str(id(ws))
 with core.tx() as c: c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,u['id'],NODE_ID))
 try:
  async for msg in ws:
   if msg.type==web.WSMsgType.TEXT:
    x={}
    try:
     x=json.loads(msg.data)
     if not isinstance(x,dict): raise ValueError('frame must be object')
     if x.get('type')=='subscribe':
      cid=core.as_id(x.get('channel_id')); _ws_allow(u['id'],cid); subscriptions.setdefault(ws,set()).add(cid); sent_events.setdefault(ws,{})
      if cid not in sent_events[ws]: sent_events[ws][cid]=core.head(cid)
      await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':core.head(cid)})
     elif x.get('type')=='resume':
      cid=core.as_id(x.get('channel_id')); _ws_allow(u['id'],cid); subscriptions.setdefault(ws,set()).add(cid)
      raw_since=x.get('since_event_id')
      if not core.is_int(raw_since) and not (isinstance(raw_since,str) and raw_since.isdigit()): raise ValueError('invalid since_event_id')
      since=int(raw_since)
      sent_events.setdefault(ws,{})
      earliest=core.db().execute('SELECT MIN(event_id) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
      if since<0 and earliest is not None:
       await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':int(earliest)})
      rows=core.db().execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since))
      for r in rows:
       frame=json.loads(r['payload'])
       await ws.send_json(frame)
       sent_events[ws][cid]=int(frame.get('event_id',sent_events[ws].get(cid,0)))
      await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':core.head(cid)})
     else:
      await ws.send_json({'type':'error','error':'unknown frame type','channel_id':x.get('channel_id') if isinstance(x,dict) else None})
    except core.Failure as e:
     try:
      await ws.send_json({'type':'error','error':e.msg,'channel_id':x.get('channel_id') if isinstance(x,dict) else None})
     except Exception: pass
    except Exception:
     try: await ws.send_json({'type':'error','error':'invalid frame','channel_id':x.get('channel_id') if isinstance(x,dict) else None})
     except Exception: pass
 finally:
  with core.tx() as c: c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
  sockets.discard(ws); ALL.discard(ws); subscriptions.pop(ws,None); sent_events.pop(ws,None)
 return ws
async def tail_loop():
 pos=0
 while True:
  try:
   rows=core.db().execute('SELECT seq,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
   for r in rows:
    pos=r['seq']; frame=json.loads(r['payload'])
    for ws in list(sockets):
     if frame.get('type')=='user.updated' or frame.get('channel_id')==0:
      try: await ws.send_json(frame)
      except Exception: pass
      continue
     if frame.get('channel_id') not in subscriptions.get(ws,set()): continue
     if int(frame.get('event_id',0)) <= sent_events.setdefault(ws,{}).get(frame.get('channel_id'),0): continue
     try:
      await ws.send_json(frame)
      sent_events[ws][frame.get('channel_id')]=int(frame.get('event_id',0))
     except Exception: sockets.discard(ws)
  except Exception: pass
  await asyncio.sleep(.1)
async def startup(app):
 app['tail']=asyncio.create_task(tail_loop())
async def cleanup(app):
 app['tail'].cancel()
def make_app():
 app=web.Application(middlewares=[mw],client_max_size=67108864)
 app.router.add_get('/api/health',health)
 app.router.add_get('/',index)
 app.router.add_get('/static/{name:.*}',static_file)
 app.router.add_get('/api/ws',ws_handler)
 for name in ('api_auth','api_workspaces','api_channels','api_messages','api_features','api_static'):
  try:
   mod=__import__(name)
   if hasattr(mod,'routes'): app.add_routes(mod.routes)
  except ModuleNotFoundError: pass
 app.on_startup.append(startup); app.on_cleanup.append(cleanup)
 return app
if __name__=='__main__': web.run_app(make_app(),host='127.0.0.1',port=PORT,access_log=None)

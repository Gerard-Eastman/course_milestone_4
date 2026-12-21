import os,sys,json,asyncio,traceback,sqlite3
from aiohttp import web,WSMsgType
from core import *
from api_auth import routes as auth_routes
from api_workspaces import routes as workspace_routes
from api_channels import routes as channel_routes
from api_messages import routes as message_routes
from api_features import routes as feature_routes
from api_static import routes as static_routes
NODE=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
SOCKETS=set(); SUBS={}; LAST={}; LOCKS={}; POS=0
routes=web.RouteTableDef()
@routes.get('/api/health')
async def health(req): return web.json_response({'status':'ok','node_id':NODE})
@routes.get('/')
async def index(req): return web.Response(text=open('/app/static/index.html').read(),content_type='text/html')
@routes.get('/api/ws')
async def ws_handler(req):
    ws=web.WebSocketResponse(); await ws.prepare(req); SOCKETS.add(ws); SUBS[ws]=set(); LAST[ws]={}; LOCKS[ws]=asyncio.Lock(); conn_id=f'{NODE}:{id(ws)}'; CONN.execute('insert or replace into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,req['user']['id'],NODE))
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            try:
                d=json.loads(msg.data)
                if not isinstance(d,dict): raise ValueError('invalid frame')
                typ=d.get('type'); cid=as_id(d.get('channel_id'))
                if typ in ('subscribe','resume') and cid:
                    c=get_channel(cid); role=role_of(req['user']['id'],c['workspace_id'])
                    allowed=can_access(req['user']['id'],cid)
                    if not allowed and not c['is_private'] and not c['is_dm']:
                        w=CONN.execute('select join_mode from workspaces where id=?',(c['workspace_id'],)).fetchone()
                        allowed=bool(w and w['join_mode']=='open' and role is None)
                    if not allowed:
                        await ws.send_json({'type':'error','error':'forbidden','channel_id':cid}); continue
                    was_subscribed = cid in SUBS[ws]
                    SUBS[ws].add(cid)
                    if typ=='subscribe':
                        async with LOCKS[ws]:
                            snap=head(CONN,cid)
                            if was_subscribed:
                                start=LAST[ws].get(cid,0)
                                for rr in CONN.execute('select payload,event_id from events where channel_id=? and event_id>? and event_id<=? order by event_id',(cid,start,snap)):
                                    await ws.send_str(rr['payload'])
                                    LAST[ws][cid]=rr['event_id']
                            else:
                                LAST[ws][cid]=snap
                            await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':snap})
                    else:
                        since=d.get('since_event_id',0)
                        if not is_int(since):
                            await ws.send_json({'type':'error','error':'invalid since_event_id','channel_id':cid}); continue
                        earliest=CONN.execute('select min(event_id) e from events where channel_id=?',(cid,)).fetchone()['e']
                        if since<0 and earliest is not None:
                            await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                        for r in CONN.execute('select payload,event_id from events where channel_id=? and event_id>? order by event_id',(cid,max(since,0))):
                            await ws.send_str(r['payload']); LAST[ws][cid]=r['event_id']
                        await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head(CONN,cid)})
                else:
                    await ws.send_json({'type':'error','error':'unknown websocket frame'})
            except Exception as ex:
                await ws.send_json({'type':'error','error':str(ex)})
    finally:
        SOCKETS.discard(ws); SUBS.pop(ws,None); LAST.pop(ws,None); LOCKS.pop(ws,None); CONN.execute('delete from presence where conn_id=?',(conn_id,))
    return ws
async def tail_loop():
    global POS
    POS=CONN.execute('select coalesce(max(seq),0) from events').fetchone()[0]
    while True:
        try:
            rows=CONN.execute('select seq,channel_id,event_id,payload from events where seq>? order by seq',(POS,)).fetchall()
            for r in rows:
                POS=r['seq']
                if r['channel_id']==0:
                    targets=list(SOCKETS)
                else:
                    targets=[w for w in SOCKETS if r['channel_id'] in SUBS.get(w,set()) and r['event_id']>LAST.get(w,{}).get(r['channel_id'],0)]
                for w in targets:
                    try:
                        async with LOCKS[w]:
                            if r['event_id']>LAST.get(w,{}).get(r['channel_id'],0):
                                await w.send_str(r['payload']); LAST[w][r['channel_id']]=r['event_id']
                    except Exception: pass
        except Exception: pass
        await asyncio.sleep(.05)
@web.middleware
async def mw(req,handler):
    try:
        if req.path.startswith('/api/') and req.path not in ('/api/health','/api/auth/register','/api/auth/login'):
            tok=req.headers.get('Authorization','')
            if tok.lower().startswith('bearer '): tok=tok[7:].strip()
            else: tok=req.query.get('token','') if req.path=='/api/ws' else ''
            u=CONN.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone()
            if not u:return web.json_response({'error':'unauthorized'},status=401)
            req['user']=u
        return await handler(req)
    except Failure as e:return web.json_response({'error':e.msg},status=e.status)
    except sqlite3.IntegrityError:return web.json_response({'error':'conflict'},status=409)
    except web.HTTPException as e:return web.json_response({'error':e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc();return web.json_response({'error':'internal: '+repr(e)},status=500)
app=web.Application(middlewares=[mw],client_max_size=67108864);app.add_routes(routes);app.add_routes(static_routes);app.add_routes(auth_routes);app.add_routes(workspace_routes);app.add_routes(channel_routes);app.add_routes(message_routes);app.add_routes(feature_routes)
async def on_start(app): app['tail']=asyncio.create_task(tail_loop())
async def on_stop(app): app['tail'].cancel()
app.on_startup.append(on_start);app.on_cleanup.append(on_stop)
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=PORT)

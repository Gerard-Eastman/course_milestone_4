import os,sys,json,asyncio,traceback,sqlite3
from aiohttp import web,WSMsgType
from core import db,Failure,user_obj,can_access,head,as_id
import api_auth
import api_workspaces, api_channels, api_messages, api_features, api_static
NODE=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
SOCKETS={}
TAIL_POS=0
PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
@web.middleware
async def mw(request,handler):
    try:
        if request.path.startswith('/api/') and request.path not in PUBLIC and request.path!='/api/ws':
            h=request.headers.get('Authorization','')
            if not h.lower().startswith('bearer ') or not h[7:]: raise Failure(401,'unauthorized')
            tok=h[7:]; c=db()
            try:r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone()
            finally:c.close()
            if not r: raise Failure(401,'unauthorized')
            request['user']=r
        return await handler(request)
    except Failure as e:return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e:return web.json_response({'error':e.reason or 'error'},status=e.status)
    except sqlite3.IntegrityError:
        return web.json_response({'error':'conflict'},status=409)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
async def health(request): return web.json_response({'status':'ok','node_id':NODE})
async def index(request):
    p='/app/static/index.html'
    if not os.path.exists(p): return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
    return web.Response(text=open(p).read(),content_type='text/html',headers={'Cache-Control':'no-store'})
async def ws_handler(request):
    tok=request.query.get('token','')
    c=db()
    try:
        user=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone()
    finally:
        c.close()
    if not user:
        return web.json_response({'error':'unauthorized'},status=401)
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    subs={}
    SOCKETS[ws]=(user['id'],subs)
    try:
        async for incoming in ws:
            if incoming.type!=WSMsgType.TEXT:
                continue
            try:
                data=json.loads(incoming.data)
            except Exception:
                await ws.send_json({'type':'error','error':'invalid JSON'})
                continue
            cid=as_id(data.get('channel_id'))
            if data.get('type') not in ('subscribe','resume') or cid is None:
                await ws.send_json({'type':'error','error':'invalid frame'})
                continue
            c=db()
            try:
                channel=c.execute('select * from channels where id=?',(cid,)).fetchone()
                if not channel:
                    await ws.send_json({'type':'error','channel_id':cid,'error':'not found'})
                    continue
                allowed=can_access(c,channel,user['id']) or (not channel['is_dm'] and not channel['is_private'])
                if not allowed:
                    await ws.send_json({'type':'error','channel_id':cid,'error':'forbidden'})
                    continue
                current_head=head(c,cid)
                if data['type']=='subscribe':
                    if cid not in subs: subs[cid]=current_head
                    await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':current_head})
                else:
                    since=data.get('since_event_id',0)
                    if not isinstance(since,int) or isinstance(since,bool):
                        await ws.send_json({'type':'error','channel_id':cid,'error':'invalid since_event_id'}); continue
                    if since<0:
                        await ws.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':1})
                        since=0
                    rows=c.execute('select payload from events where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall()
                    for row in rows:
                        await ws.send_str(row['payload'])
                    subs[cid]=head(c,cid)
                    await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head(c,cid)})
            finally:
                c.close()
    finally:
        SOCKETS.pop(ws,None)
    return ws

async def tail_loop():
    global TAIL_POS
    c=db()
    try:
        TAIL_POS=c.execute('select coalesce(max(seq),0) from events').fetchone()[0]
    finally:
        c.close()
    while True:
        await asyncio.sleep(0.05)
        c=db()
        try:
            rows=c.execute('select seq,channel_id,event_id,payload from events where seq>? order by seq',(TAIL_POS,)).fetchall()
            for row in rows:
                TAIL_POS=row['seq']
                for ws,(uid,subs) in list(SOCKETS.items()):
                    if ws.closed:
                        continue
                    if row['channel_id']==0 or (row['channel_id'] in subs and row['event_id']>subs[row['channel_id']]):
                        try:
                            await ws.send_str(row['payload'])
                            if row['channel_id'] in subs: subs[row['channel_id']]=row['event_id']
                        except Exception:
                            pass
        finally:
            c.close()

async def on_start(app):
    app['tail_task']=asyncio.create_task(tail_loop())
async def on_cleanup(app):
    app['tail_task'].cancel()

app=web.Application(middlewares=[mw],client_max_size=67108864)
app.on_startup.append(on_start)
app.on_cleanup.append(on_cleanup)
app.router.add_get('/api/health',health)
app.router.add_get('/',index)
app.router.add_get('/api/ws',ws_handler)
app.add_routes(api_auth.routes)
app.add_routes(api_workspaces.routes)
app.add_routes(api_channels.routes)
app.add_routes(api_messages.routes)
app.add_routes(api_features.routes)
app.add_routes(api_static.routes)
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=PORT)

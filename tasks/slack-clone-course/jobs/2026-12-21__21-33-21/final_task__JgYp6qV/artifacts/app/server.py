import os,asyncio,json,traceback
import notify
from aiohttp import web
from core import db,auth_token,Fail
import api_auth,api_workspaces,api_channels,api_messages,api_features,api_static
NODE=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
WAKE=asyncio.Event()
PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
async def mw(app,handler):
    async def m(req):
        if req.path.startswith('/api/') and req.path not in PUBLIC:
            tok=req.headers.get('Authorization','')
            if tok.lower().startswith('bearer '): tok=tok[7:].strip()
            elif req.path == '/api/ws': tok=req.query.get('token','')
            else: tok=''
            c=db(); u=auth_token(c,tok); c.close()
            if not u: return web.json_response({'error':'unauthorized'},status=401)
            req['user']=u
        try: return await handler(req)
        except Fail as e: return web.json_response({'error':e.msg},status=e.status)
        except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
        except Exception as e:
            traceback.print_exc(); return web.json_response({'error':'internal: '+repr(e)},status=500)
    return m
async def health(req): return web.json_response({'status':'ok','node_id':NODE})
async def index(req):
    p='/app/static/index.html'
    try: body=open(p).read()
    except: body='<html><body>Huddle</body></html>'
    return web.Response(text=body,content_type='text/html')
async def notfound(req): return web.json_response({'error':'not found'},status=404)
async def ws_handler(req):
    from core import db,get_channel,can_access,can_reach,is_ch_member,head,as_id
    uid=req['user']['id']
    import secrets
    conn_id=str(NODE)+':'+secrets.token_hex(8)
    pc=db()
    try:
        pc.execute('DELETE FROM presence WHERE node_id=?',(NODE,))
        pc.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,uid,NODE))
        pc.commit()
    finally:
        pc.close()
    ws=web.WebSocketResponse()
    await ws.prepare(req)
    queue=asyncio.Queue()
    subs={}
    gc0=db()
    try:
        grow=gc0.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0').fetchone()
        global_pos=grow['n']
    finally:
        gc0.close()
    async def writer():
        while True:
            item=await queue.get()
            if item is None: return
            await ws.send_str(json.dumps(item,separators=(',',':')))
    async def send_error(text,cid=None):
        x={'type':'error','error':text}
        if cid is not None: x['channel_id']=cid
        await queue.put(x)
    global_pos=[global_pos]
    async def poll():
        while not ws.closed:
            try:
                c=db()
                grows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=0 AND event_id>? ORDER BY event_id',(global_pos[0],)).fetchall()
                for grow in grows:
                    await queue.put(json.loads(grow['payload']))
                    global_pos[0]=grow['event_id']
                for cid,pos in list(subs.items()):
                    rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,pos)).fetchall()
                    for row in rows:
                        frame=json.loads(row['payload'])
                        await queue.put(frame)
                        subs[cid]=row['event_id']
                c.close()
            except Exception:
                pass
            try: await asyncio.wait_for(WAKE.wait(),.1)
            except asyncio.TimeoutError: pass
            WAKE.clear()
    wt=asyncio.create_task(writer()); pt=asyncio.create_task(poll())
    try:
        async for incoming in ws:
            if incoming.type==web.WSMsgType.TEXT:
                try: data=json.loads(incoming.data)
                except Exception:
                    await send_error('invalid JSON'); continue
                if not isinstance(data,dict):
                    await send_error('invalid frame'); continue
                typ=data.get('type'); cid=as_id(data.get('channel_id'))
                if typ not in ('subscribe','resume'):
                    await send_error('unknown type',cid); continue
                if cid is None:
                    await send_error('invalid channel_id'); continue
                c=db()
                try: ch=get_channel(c,cid)
                except Exception:
                    c.close(); await send_error('unknown channel',cid); continue
                allowed=can_reach(c,ch,uid)
                if not allowed:
                    c.close(); await send_error('forbidden',cid); continue
                if typ=='subscribe':
                    h=head(c,cid); c.close()
                    if cid not in subs: subs[cid]=h
                    await queue.put({'type':'subscribed','channel_id':cid,'head_event_id':h})
                else:
                    since=data.get('since_event_id')
                    if not isinstance(since,int) or isinstance(since,bool):
                        c.close(); await send_error('invalid since_event_id',cid); continue
                    h=head(c,cid); earliest=max(1,h-999)
                    if since+1<earliest:
                        await queue.put({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                        since=earliest-1
                    rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
                    frames=[json.loads(x['payload']) for x in rows]
                    c.close()
                    for frame in frames: await queue.put(frame)
                    subs[cid]=h
                    await queue.put({'type':'resumed','channel_id':cid,'head_event_id':h})
            elif incoming.type==web.WSMsgType.ERROR:
                break
    finally:
        pt.cancel(); wt.cancel()
        await asyncio.gather(pt,wt,return_exceptions=True)
        pc=db()
        try:
            pc.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,)); pc.commit()
        finally:
            pc.close()
    return ws
async def main():
    import core
    core.ON_COMMIT.extend([WAKE.set,notify.publish])
    app=web.Application(middlewares=[mw],client_max_size=67108864)
    async def startup(app):
        notify.start(WAKE.set)
    app.on_startup.append(startup)
    app.router.add_get('/api/health',health); app.router.add_get('/',index)
    app.router.add_get('/api/ws',ws_handler)
    app.add_routes(api_auth.routes); app.add_routes(api_workspaces.routes); app.add_routes(api_channels.routes); app.add_routes(api_messages.routes); app.add_routes(api_features.routes); app.add_routes(api_static.routes)
    app.router.add_route('*','/{tail:.*}',notfound)
    return app
web.run_app(main(),host='127.0.0.1',port=PORT)

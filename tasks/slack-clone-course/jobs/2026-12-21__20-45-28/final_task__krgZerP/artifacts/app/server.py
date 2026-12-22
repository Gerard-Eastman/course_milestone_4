import os, json, asyncio, traceback
from aiohttp import web, WSMsgType
import sqlite3
from core import db, Failure, can_access, can_reach, head
import api_auth, api_workspaces, api_channels, api_messages, api_features, api_static
NODE_ID=int(os.environ.get('NODE_ID','0'))
PORT=int(os.environ.get('PORT','8000'))
SOCKETS=[]
ALL=[]
TAIL_POS=None
PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
async def mw(app,handler):
    async def middleware(request):
        try:
            if request.path.startswith('/api/') and request.path not in PUBLIC:
                raw=request.headers.get('Authorization','')
                if raw.lower().startswith('bearer '): t=raw[7:].strip()
                elif request.path=='/api/ws': t=request.query.get('token','')
                else: t=''
                if not t: return web.json_response({'error':'unauthorized'},status=401)
                c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close()
                if not r: return web.json_response({'error':'unauthorized'},status=401)
                request['user']=r
            return await handler(request)
        except Failure as e: return web.json_response({'error':e.msg},status=e.status)
        except web.HTTPException as e: return web.json_response({'error':e.reason},status=e.status)
        except Exception as e:
            traceback.print_exc()
            return web.json_response({'error':'internal: '+repr(e)},status=500)
    return middleware
async def health(request): return web.json_response({'status':'ok','node_id':NODE_ID})
async def index(request):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
async def ws_handler(request):
    ws=web.WebSocketResponse()
    conn_id=str(NODE_ID)+':'+str(id(ws))
    pc=db(); pc.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,request['user']['id'],NODE_ID)); pc.close()
    await ws.prepare(request)
    q=asyncio.Queue()
    state={}
    SOCKETS.append((ws,q,state)); ALL.append((ws,q,state))
    async def writer():
        while True:
            frame=await q.get()
            if frame is None: return
            await ws.send_str(json.dumps(frame))
    wt=asyncio.create_task(writer())
    def error(text,ch=None):
        x={'type':'error','error':text}
        if isinstance(ch,int): x['channel_id']=ch
        return x
    def allowed(c,ch,uid):
        row=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
        if not row: return False
        if row['is_dm']:
            return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone())
        if row['is_private']:
            return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone())
        return True
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            try: b=json.loads(msg.data)
            except Exception:
                await q.put(error('invalid json')); continue
            if not isinstance(b,dict) or b.get('type') not in ('subscribe','resume'):
                await q.put(error('unknown type')); continue
            ch=b.get('channel_id')
            if isinstance(ch,str) and ch.isdigit(): ch=int(ch)
            if not isinstance(ch,int) or isinstance(ch,bool):
                await q.put(error('invalid channel_id',ch if isinstance(ch,int) else None)); continue
            c=db()
            try:
                row=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
                if not row:
                    await q.put(error('unknown channel',ch)); continue
                if not can_reach(c,row,request['user']['id']):
                    await q.put(error('forbidden',ch)); continue
                h=head(c,ch)
                if b['type']=='subscribe':
                    if ch not in state: state[ch]=h
                    await q.put({'type':'subscribed','channel_id':ch,'head_event_id':h})
                else:
                    k=b.get('since_event_id')
                    if not isinstance(k,int) or isinstance(k,bool):
                        await q.put(error('invalid since_event_id',ch)); continue
                    earliest=max(1,h-999)
                    state[ch]=h
                    if k+1<earliest:
                        await q.put({'type':'resume.gap','channel_id':ch,'earliest_event_id':earliest})
                        k=earliest-1
                    rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? AND event_id<=? ORDER BY event_id',(ch,k,h)).fetchall()
                    for x in rows: await q.put(json.loads(x['payload']))
                    await q.put({'type':'resumed','channel_id':ch,'head_event_id':h})
            finally: c.close()
    finally:
        if (ws,q,state) in SOCKETS: SOCKETS.remove((ws,q,state))
        if (ws,q,state) in ALL: ALL.remove((ws,q,state))
        pc=db(); pc.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,)); pc.close()
        await q.put(None); wt.cancel()
    return ws
async def tail_loop():
    global TAIL_POS
    c=db()
    TAIL_POS=c.execute('SELECT COALESCE(MAX(seq),0) n FROM events').fetchone()['n']
    c.close()
    while True:
        try:
            c=db()
            rows=c.execute('SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq',(TAIL_POS,)).fetchall()
            c.close()
            for r in rows:
                TAIL_POS=r['seq']; frame=json.loads(r['payload'])
                targets=list(ALL) if r['channel_id']==0 else list(SOCKETS)
                for ws,q,state in targets:
                    if r['channel_id']==0:
                        if not ws.closed: await q.put(frame)
                    elif not ws.closed and r['channel_id'] in state and r['event_id']>state[r['channel_id']]:
                        state[r['channel_id']]=r['event_id']; await q.put(frame)
            await asyncio.sleep(.05)
        except Exception:
            await asyncio.sleep(.1)
async def on_start(app):
    app['tailer']=asyncio.create_task(tail_loop())
async def on_stop(app):
    app['tailer'].cancel()

app=web.Application(middlewares=[mw],client_max_size=67108864)
app.on_startup.append(on_start)
app.on_cleanup.append(on_stop)
app.router.add_get('/api/health',health)
app.router.add_get('/',index)
app.router.add_get('/api/ws',ws_handler)
app.add_routes(api_auth.routes); app.add_routes(api_workspaces.routes); app.add_routes(api_channels.routes); app.add_routes(api_messages.routes); app.add_routes(api_features.routes); app.add_routes(api_static.routes)
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=PORT)

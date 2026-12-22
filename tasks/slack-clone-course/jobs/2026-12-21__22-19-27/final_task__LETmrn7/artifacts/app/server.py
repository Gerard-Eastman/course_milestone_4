import os, json, traceback, asyncio
from aiohttp import web, WSMsgType
from core import db, Failure, get_channel, can_access, head, as_id, is_int, ON_COMMIT
import api_auth, api_workspaces, api_channels, api_messages, api_features, api_static
import notify

NODE_ID=int(os.environ.get("NODE_ID","0"))
routes=web.RouteTableDef()
clients=[]
ALL=[]
WAKE=asyncio.Event()
presence_counter=0

@routes.get("/api/health")
async def health(request):
    return web.json_response({"status":"ok","node_id":NODE_ID})

@routes.get("/api/ws")
async def ws_handler(request):
    global presence_counter
    user=request["user"]
    presence_counter += 1
    conn_id=f"{NODE_ID}:{presence_counter}"
    c0=db()
    c0.execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,int(user["id"]),NODE_ID))
    c0.close()
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    q=asyncio.Queue()
    subscriptions={}
    client={"ws":ws,"queue":q,"subs":subscriptions,"user_id":int(user["id"])}
    clients.append(client)
    ALL.append(client)

    async def writer():
        while True:
            frame=await q.get()
            await ws.send_str(json.dumps(frame,separators=(",",":")))

    wt=asyncio.create_task(writer())

    async def error(msg, channel_id=None):
        x={"type":"error","error":msg}
        if channel_id is not None: x["channel_id"]=int(channel_id)
        await q.put(x)

    try:
        async for item in ws:
            if item.type==WSMsgType.ERROR:
                break
            if item.type!=WSMsgType.TEXT:
                continue
            try:
                obj=json.loads(item.data)
                if not isinstance(obj,dict):
                    raise ValueError()
            except Exception:
                await error("invalid JSON")
                continue
            typ=obj.get("type")
            if typ not in ("subscribe","resume"):
                await error("unknown type")
                continue
            cid=as_id(obj.get("channel_id"))
            if cid is None:
                await error("invalid channel_id")
                continue
            c=db()
            ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            if not ch:
                c.close(); await error("unknown channel",cid); continue
            from core import can_reach
            allowed=can_reach(c,ch,client["user_id"])
            if not allowed:
                c.close(); await error("forbidden",cid); continue
            if typ=="subscribe":
                h=head(c,cid); c.close()
                if cid not in subscriptions:
                    subscriptions[cid]=h
                await q.put({"type":"subscribed","channel_id":cid,"head_event_id":h})
                continue
            since=obj.get("since_event_id")
            if not is_int(since):
                c.close(); await error("invalid since_event_id",cid); continue
            rows=c.execute("SELECT event_id,payload FROM events WHERE channel_id=? ORDER BY event_id",(cid,)).fetchall()
            h=int(rows[-1]["event_id"]) if rows else 0
            earliest=max(1,h-999)
            if since+1<earliest:
                await q.put({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                rows=[r for r in rows if int(r["event_id"])>=earliest]
            else:
                rows=[r for r in rows if int(r["event_id"])>since]
            subscriptions[cid]=h
            c.close()
            for r in rows:
                await q.put(json.loads(r["payload"]))
            await q.put({"type":"resumed","channel_id":cid,"head_event_id":h})
    finally:
        c0=db()
        c0.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,))
        c0.close()
        if client in clients:
            clients.remove(client)
        if client in ALL:
            ALL.remove(client)
        wt.cancel()
        try:
            await wt
        except asyncio.CancelledError:
            pass
        if not ws.closed:
            await ws.close()
    return ws

async def tail_loop(app):
    position=0
    c=db()
    r=c.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()
    position=int(r["n"])
    c.close()
    while True:
        try:
            c=db()
            rows=c.execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq",(position,)).fetchall()
            c.close()
            for r in rows:
                position=int(r["seq"])
                frame=json.loads(r["payload"])
                cid=int(r["channel_id"])
                if cid==0:
                    for client in list(ALL):
                        await client["queue"].put(frame)
                    continue
                for client in list(clients):
                    if cid in client["subs"] and int(r["event_id"])>client["subs"][cid]:
                        client["subs"][cid]=int(r["event_id"])
                        await client["queue"].put(frame)
            try:
                await asyncio.wait_for(WAKE.wait(),0.1)
            except asyncio.TimeoutError:
                pass
            WAKE.clear()
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(.1)

async def mw(app,handler):
    async def middleware(request):
        try:
            if request.path.startswith("/api/") and request.path not in ("/api/health","/api/auth/register","/api/auth/login"):
                h=request.headers.get("Authorization","")
                token=h[7:] if len(h)>=7 and h[:7].lower()=="bearer " else request.query.get("token","") if request.path=="/api/ws" else ""
                if not token:
                    return web.json_response({"error":"unauthorized"},status=401)
                c=db()
                r=c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone()
                c.close()
                if not r:
                    return web.json_response({"error":"unauthorized"},status=401)
                request["user"]=r
            return await handler(request)
        except Failure as e:
            return web.json_response({"error":e.msg},status=e.status)
        except web.HTTPException as e:
            return web.json_response({"error":e.reason},status=e.status)
        except Exception as e:
            traceback.print_exc()
            return web.json_response({"error":"internal: "+repr(e)},status=500)
    return middleware

async def index(request):
    p="/app/static/index.html"
    if os.path.exists(p):
        with open(p) as f: return web.Response(text=f.read(),content_type="text/html")
    return web.Response(text="<html><body>Huddle</body></html>",content_type="text/html")

async def startup(app):
    ON_COMMIT.append(WAKE.set)
    ON_COMMIT.append(notify.publish)
    notify.start(WAKE.set)
    app["tailer"]=asyncio.create_task(tail_loop(app))

async def cleanup(app):
    app["tailer"].cancel()
    try: await app["tailer"]
    except asyncio.CancelledError: pass

async def main():
    app=web.Application(middlewares=[mw],client_max_size=67108864)
    app.add_routes(api_auth.routes)
    app.add_routes(api_workspaces.routes)
    app.add_routes(api_channels.routes)
    app.add_routes(api_messages.routes)
    app.add_routes(api_features.routes)
    app.add_routes(api_static.routes)
    app.add_routes(routes)
    app.router.add_get("/",index)
    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)
    runner=web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner,"127.0.0.1",int(os.environ.get("PORT","8000"))).start()
    await asyncio.Event().wait()

if __name__=="__main__":
    asyncio.run(main())

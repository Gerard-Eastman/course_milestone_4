import os, json, asyncio, traceback
from aiohttp import web, WSMsgType
from core import getdb, Failure, can_access, get_channel, as_id, is_int
import api_auth, api_workspaces, api_channels, api_messages, api_features, api_static

NODE_ID=int(os.environ.get("NODE_ID","0"))
PORT=int(os.environ.get("PORT","8000"))
CLIENTS=[]

routes=web.RouteTableDef()

@routes.get("/api/health")
async def health(request):
    return web.json_response({"status":"ok","node_id":NODE_ID})

@routes.get("/")
async def index(request):
    try:
        data=open("/app/static/index.html").read()
    except Exception:
        data="<html><body><h1>Huddle</h1></body></html>"
    return web.Response(text=data,content_type="text/html")

@web.middleware
async def mw(request, handler):
    public=request.path in ("/api/health","/api/auth/register","/api/auth/login")
    if request.path.startswith("/api/") and not public:
        token=request.headers.get("Authorization","")
        if token.lower().startswith("bearer "):
            token=token[7:].strip()
        elif request.path=="/api/ws":
            token=request.query.get("token","")
        else:
            token=""
        if not token:
            return web.json_response({"error":"unauthorized"},status=401)
        u=getdb().execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone()
        if not u:
            return web.json_response({"error":"unauthorized"},status=401)
        request["user"]=u
    try:
        return await handler(request)
    except Failure as e:
        return web.json_response({"error":e.msg},status=e.status)
    except web.HTTPException as e:
        return web.json_response({"error":e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({"error":"internal: "+repr(e)},status=500)

async def send_error(ws, text, cid=None):
    x={"type":"error","error":text}
    if cid is not None: x["channel_id"]=cid
    await ws.send_json(x)

async def ws_handler(request):
    import uuid
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    conn_id=str(NODE_ID)+":"+uuid.uuid4().hex
    try:
        getdb().execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,request["user"]["id"],NODE_ID))
    except Exception:
        pass
    state={"ws":ws,"subs":{},"last_seq":0,"conn_id":conn_id}
    CLIENTS.append(state)
    try:
        async for item in ws:
            if item.type==WSMsgType.ERROR:
                break
            if item.type!=WSMsgType.TEXT:
                continue
            try:
                obj=json.loads(item.data)
                if not isinstance(obj,dict):
                    raise ValueError
            except Exception:
                await send_error(ws,"invalid JSON")
                continue
            typ=obj.get("type")
            if typ not in ("subscribe","resume"):
                await send_error(ws,"unknown type")
                continue
            cid=obj.get("channel_id")
            if not is_int(cid) and not (isinstance(cid,str) and cid.isdigit()):
                await send_error(ws,"invalid channel_id")
                continue
            cid=int(cid)
            c=getdb()
            ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            if not ch:
                await send_error(ws,"unknown channel",cid)
                continue
            from core import can_reach
            if not can_reach(ch,request["user"]["id"],c):
                await send_error(ws,"forbidden",cid)
                continue
            head=int(c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?",(cid,)).fetchone()["n"])
            if typ=="subscribe":
                if cid not in state["subs"]:
                    state["subs"][cid]=head
                await ws.send_json({"type":"subscribed","channel_id":cid,"head_event_id":head})
                continue
            since=obj.get("since_event_id")
            if not is_int(since):
                await send_error(ws,"invalid since_event_id",cid)
                continue
            earliest=max(1,head-999)
            state["subs"][cid]=head
            if since+1<earliest:
                await ws.send_json({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                start=earliest
            else:
                start=since+1
            rows=c.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>=? AND event_id<=? ORDER BY event_id",(cid,start,head))
            for row in rows:
                await ws.send_str(row["payload"])
            await ws.send_json({"type":"resumed","channel_id":cid,"head_event_id":head})
    finally:
        if state in CLIENTS:
            CLIENTS.remove(state)
        try:
            getdb().execute("DELETE FROM presence WHERE conn_id=?",(state["conn_id"],))
        except Exception:
            pass
    return ws

async def tail_loop(app):
    pos=int(getdb().execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"])
    while True:
        try:
            rows=list(getdb().execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq LIMIT 500",(pos,)))
            for row in rows:
                pos=row["seq"]
                for st in list(CLIENTS):
                    if row["channel_id"]==0:
                        try: await st["ws"].send_str(row["payload"])
                        except Exception:
                            if st in CLIENTS: CLIENTS.remove(st)
                    elif row["channel_id"] in st["subs"] and row["event_id"]>st["subs"][row["channel_id"]]:
                        try:
                            await st["ws"].send_str(row["payload"])
                            st["subs"][row["channel_id"]]=row["event_id"]
                        except Exception:
                            if st in CLIENTS: CLIENTS.remove(st)
            await asyncio.sleep(0.05 if rows else 0.1)
        except asyncio.CancelledError:
            return
        except Exception:
            await asyncio.sleep(0.1)

async def main():
    app=web.Application(middlewares=[mw],client_max_size=67108864)
    app.add_routes(api_auth.routes)
    app.add_routes(api_workspaces.routes)
    app.add_routes(api_channels.routes)
    app.add_routes(api_messages.routes)
    app.add_routes(api_features.routes)
    app.add_routes(api_static.routes)
    app.add_routes(routes)
    app.router.add_get("/api/ws",ws_handler)
    async def on_start(app):
        app["tail_task"]=asyncio.create_task(tail_loop(app))
    async def on_cleanup(app):
        app["tail_task"].cancel()
        await app["tail_task"]
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_cleanup)
    return app

if __name__=="__main__":
    web.run_app(main(),host="127.0.0.1",port=PORT,access_log=None)

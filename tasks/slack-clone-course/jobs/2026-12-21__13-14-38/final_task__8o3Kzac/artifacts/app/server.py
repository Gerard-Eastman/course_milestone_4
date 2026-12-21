import os, sys, json, asyncio, traceback, importlib
from aiohttp import web, WSMsgType
import core

NODE_ID = int(os.environ.get("NODE_ID", "0"))
PORT = int(os.environ.get("PORT", "8000"))
routes = web.RouteTableDef()
sockets = set()

@web.middleware
async def mw(request, handler):
    if request.path == "/api/health":
        return await handler(request)
    if request.path.startswith("/api/") and request.path not in ("/api/auth/register", "/api/auth/login"):
        auth = request.headers.get("Authorization", "")
        token = None
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        if not token and request.path == "/api/ws":
            token = request.query.get("token")
        row = core.db().execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?", (token,)).fetchone() if token else None
        if not row:
            return web.json_response({"error": "unauthorized"}, status=401)
        request["user"] = row
    try:
        result = await handler(request)
        return result
    except core.AppError as e:
        if request.path.startswith("/api/"):
            return web.json_response({"error": e.msg}, status=e.status)
        raise
    except web.HTTPException as e:
        if request.path.startswith("/api/"):
            return web.json_response({"error": e.reason or "error"}, status=e.status)
        raise
    except Exception as e:
        traceback.print_exc()
        if request.path.startswith("/api/"):
            return web.json_response({"error": "internal: " + repr(e)}, status=500)
        raise

@routes.get("/api/health")
async def health(request):
    return web.json_response({"status": "ok", "node_id": NODE_ID})

@routes.get("/static/{name:.*}")
async def static_file(request):
    name=request.match_info["name"]
    if not name or ".." in name or name.startswith("/"):
        raise web.HTTPNotFound()
    path=os.path.join("/app/static",name)
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control":"no-store"})

@routes.get("/")
async def index(request):
    path = "/app/static/index.html"
    if os.path.exists(path):
        return web.Response(text=open(path).read(), content_type="text/html")
    return web.Response(text="<html><body><h1>Huddle</h1></body></html>", content_type="text/html")

@routes.get("/api/ws")
async def ws_handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    sockets.add(ws)
    subscriptions = {}
    sent = {}
    try:
        async def deliver(cid, since):
            rows=core.db().execute("SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,since)).fetchall()
            for row in rows:
                await ws.send_str(row["payload"])
                sent[cid]=max(sent.get(cid,0), __import__("json").loads(row["payload"])["event_id"])
        async def ticker():
            while not ws.closed:
                for cid in list(subscriptions):
                    await deliver(cid, sent.get(cid, subscriptions[cid]))
                await asyncio.sleep(.05)
        task=asyncio.create_task(ticker())
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data=json.loads(msg.data); typ=data.get("type"); cid=core.as_id(data.get("channel_id"))
                    if not cid or not core.can_access(request["user"]["id"],cid):
                        continue
                    if typ=="subscribe":
                        subscriptions[cid]=core.head(cid); sent[cid]=subscriptions[cid]
                        await ws.send_json({"type":"subscribed","channel_id":cid,"head_event_id":sent[cid]})
                    elif typ=="resume":
                        since=data.get("since_event_id",0)
                        if not core.is_int(since) or since<0: continue
                        subscriptions[cid]=since; sent[cid]=since
                        await deliver(cid,since)
                        await ws.send_json({"type":"resumed","channel_id":cid,"head_event_id":core.head(cid)})
                except Exception:
                    continue
        task.cancel()
    finally:
        if "task" in locals():
            task.cancel()
        sockets.discard(ws)
    return ws

async def tail_loop(app):
    while True:
        await asyncio.sleep(0.1)

async def on_startup(app):
    app["tailer"] = asyncio.create_task(tail_loop(app))

async def on_cleanup(app):
    app["tailer"].cancel()

def build():
    app = web.Application(middlewares=[mw], client_max_size=64*1024*1024)
    app.add_routes(routes)
    for name in ("api_auth", "api_workspaces", "api_channels", "api_messages", "api_features"):
        try:
            mod = importlib.import_module(name)
            if hasattr(mod, "routes"):
                app.add_routes(mod.routes)
        except ModuleNotFoundError:
            pass
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app

if __name__ == "__main__":
    web.run_app(build(), host="127.0.0.1", port=PORT, access_log=None)

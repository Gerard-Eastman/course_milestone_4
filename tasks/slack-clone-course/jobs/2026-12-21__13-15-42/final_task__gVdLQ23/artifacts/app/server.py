import asyncio
import importlib
import json
import os
import sqlite3
import traceback
from pathlib import Path
from aiohttp import web, WSMsgType
from core import db, fail, HuddleError

NODE_ID = int(os.environ.get("NODE_ID", "0"))
PORT = int(os.environ.get("PORT", "8000"))
SOCKETS = set()
SUBSCRIPTIONS = {}
EVENT_POS = 0
CONN_COUNTER = 0

PUBLIC = {"/api/health", "/api/auth/register", "/api/auth/login"}

@web.middleware
async def mw(request, handler):
    if request.path.startswith("/api/") and request.path not in PUBLIC and request.path != "/api/ws":
        auth = request.headers.get("Authorization", "")
        token = ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        if not token:
            token = request.query.get("token", "")
        c = db()
        u = c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?", (token,)).fetchone()
        c.close()
        if not u:
            return web.json_response({"error": "unauthorized"}, status=401)
        request["user"] = u
    try:
        result = await handler(request)
        return result
    except HuddleError as e:
        return web.json_response({"error": e.msg}, status=e.status)
    except web.HTTPException as e:
        if e.content_type == "application/json":
            return e
        try:
            obj = json.loads(e.reason)
        except Exception:
            obj = {"error": e.reason or "error"}
        return web.json_response(obj, status=e.status)
    except sqlite3.IntegrityError:
        return web.json_response({"error": "conflict"}, status=409)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({"error": "internal: " + repr(e)}, status=500)

async def health(request):
    return web.json_response({"status": "ok", "node_id": NODE_ID})

async def static_file(request):
    name=request.match_info["name"]
    if "/" in name or name.startswith("."):
        raise web.HTTPNotFound()
    p=Path("/app/static")/name
    if not p.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(p, headers={"Cache-Control":"no-store"})

async def index(request):
    p = Path("/app/static/index.html")
    if not p.exists():
        return web.Response(text="<html><body>Huddle</body></html>", content_type="text/html")
    return web.Response(text=p.read_text(), content_type="text/html")

async def ws_handler(request):
    global CONN_COUNTER
    token = request.query.get("token", "")
    c = db()
    u = c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?", (token,)).fetchone()
    c.close()
    if not u:
        return web.json_response({"error": "unauthorized"}, status=401)
    CONN_COUNTER += 1
    conn_id=f"{NODE_ID}:{CONN_COUNTER}"
    c=db()
    c.execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,int(u["id"]),NODE_ID))
    c.close()
    ws = web.WebSocketResponse()
    try:
        await ws.prepare(request)
    except Exception:
        c=db(); c.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,)); c.close()
        raise
    SOCKETS.add(ws)
    SUBSCRIPTIONS[ws] = {}
    uid = int(u["id"])

    def allowed(c, cid):
        ch = c.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
        if not ch:
            return False, "channel not found"
        member = c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (cid, uid)).fetchone()
        if ch["is_dm"] or ch["is_private"]:
            return bool(member), "forbidden"
        return True, ""

    async def error(text, cid=None):
        out={"type":"error","error":text}
        if cid is not None: out["channel_id"]=int(cid)
        await ws.send_json(out)

    try:
        async for msg in ws:
            if msg.type == WSMsgType.ERROR:
                break
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                frame=json.loads(msg.data)
            except Exception:
                await error("invalid JSON")
                continue
            if not isinstance(frame,dict):
                await error("frame must be an object")
                continue
            typ=frame.get("type")
            rawcid=frame.get("channel_id")
            cid=None
            if isinstance(rawcid,bool) or not isinstance(rawcid,(int,str)) or (isinstance(rawcid,str) and not rawcid.isdigit()):
                await error("invalid channel_id")
                continue
            if rawcid is None:
                await error("missing channel_id")
                continue
            cid=int(rawcid)
            if typ not in ("subscribe","resume"):
                await error("unknown type",cid)
                continue
            c=db()
            ok,why=allowed(c,cid)
            if not ok:
                c.close(); await error(why,cid); continue
            head=int(c.execute("SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?",(cid,)).fetchone()[0])
            if typ=="subscribe":
                first=cid not in SUBSCRIPTIONS[ws]
                if first: SUBSCRIPTIONS[ws][cid]=head
                c.close()
                await ws.send_json({"type":"subscribed","channel_id":cid,"head_event_id":head})
                continue
            raw=frame.get("since_event_id")
            if isinstance(raw,bool) or not isinstance(raw,int):
                c.close(); await error("invalid since_event_id",cid); continue
            since=raw
            earliest=max(1,head-999)
            if since+1 < earliest:
                await ws.send_json({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                rows=c.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>=? ORDER BY event_id",(cid,earliest)).fetchall()
            else:
                rows=c.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,since)).fetchall()
            SUBSCRIPTIONS[ws][cid]=head
            c.close()
            for row in rows:
                await ws.send_str(row["payload"])
            await ws.send_json({"type":"resumed","channel_id":cid,"head_event_id":head})
    finally:
        SOCKETS.discard(ws)
        SUBSCRIPTIONS.pop(ws,None)
        c=db(); c.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,)); c.close()
    return ws

async def tail_loop():
    global EVENT_POS
    c = db()
    EVENT_POS = c.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
    c.close()
    while True:
        try:
            c = db()
            rows = c.execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq", (EVENT_POS,)).fetchall()
            c.close()
            for row in rows:
                EVENT_POS = row["seq"]
                for ws in list(SOCKETS):
                    if ws.closed or row["channel_id"] not in SUBSCRIPTIONS.get(ws, {}):
                        continue
                    if row["event_id"] <= SUBSCRIPTIONS[ws][row["channel_id"]]:
                        continue
                    try:
                        await ws.send_str(row["payload"])
                        SUBSCRIPTIONS[ws][row["channel_id"]] = row["event_id"]
                    except Exception:
                        pass
        except Exception:
            pass
        await asyncio.sleep(0.1)

async def on_startup(app):
    c=db()
    c.execute("DELETE FROM presence WHERE node_id=?",(NODE_ID,))
    c.close()
    app["tailer"] = asyncio.create_task(tail_loop())

async def on_cleanup(app):
    app["tailer"].cancel()

def make_app():
    app = web.Application(middlewares=[mw], client_max_size=67108864)
    app.router.add_get("/", index)
    app.router.add_get("/static/{name}", static_file)
    app.router.add_get("/api/health", health)
    app.router.add_get("/api/ws", ws_handler)
    for name in ("api_auth", "api_workspaces", "api_channels", "api_messages", "api_features", "api_static"):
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
    web.run_app(make_app(), host="127.0.0.1", port=PORT, print=None)

import os, sys, json, traceback, asyncio, sqlite3
from aiohttp import web, WSMsgType
import core, notify
from core import _CONN, Failure
import api_auth, api_workspaces, api_channels, api_messages, api_static, api_features
NODE_ID=int(os.environ.get("NODE_ID","0")); PORT=int(os.environ.get("PORT","8000"))
_presence_counter=0
ALL=set()
WAKE=asyncio.Event()
PUBLIC={"/api/health","/api/auth/register","/api/auth/login"}
@web.middleware
async def mw(request, handler):
    if request.path.startswith("/api/") and request.path not in PUBLIC and request.path!="/api/ws":
        h=request.headers.get("Authorization","")
        if not h.lower().startswith("bearer ") or not h[7:]:
            return web.json_response({"error":"unauthorized"},status=401)
        r=_CONN.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(h[7:],)).fetchone()
        if not r:return web.json_response({"error":"unauthorized"},status=401)
        request["user"]=r
    try:return await handler(request)
    except Failure as e:return web.json_response({"error":e.message},status=e.status)
    except web.HTTPException as e:return web.json_response({"error":e.reason},status=e.status)
    except sqlite3.IntegrityError:return web.json_response({"error":"conflict"},status=409)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({"error":"internal: "+repr(e)},status=500)
async def health(request):return web.json_response({"status":"ok","node_id":NODE_ID})
async def on_startup(app):
    core.ON_COMMIT.extend([WAKE.set, notify.publish])
    notify.start(WAKE.set)
async def index(request):
    p="/app/static/index.html"
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type="text/html")
    return web.Response(text="<html><body><h1>Huddle</h1></body></html>",content_type="text/html")
async def ws_handler(request):
    tok=request.query.get("token","")
    if tok.lower().startswith("bearer "): tok=tok[7:]
    r=_CONN.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(tok,)).fetchone()
    if not r: return web.json_response({"error":"unauthorized"},status=401)
    global _presence_counter
    _presence_counter += 1
    conn_id=f"{NODE_ID}:{_presence_counter}"
    _CONN.execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,r["id"],NODE_ID))
    ws=web.WebSocketResponse(); await ws.prepare(request)
    ALL.add(ws)
    subscribed={}
    global_last=int(_CONN.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0").fetchone()["n"])
    send_lock=asyncio.Lock()
    async def send(obj):
        async with send_lock:
            if not ws.closed: await ws.send_json(obj)
    async def poll():
        nonlocal global_last
        while not ws.closed:
            try:
                grows=_CONN.execute("SELECT payload,event_id FROM events WHERE channel_id=0 AND event_id>? ORDER BY event_id",(global_last,)).fetchall()
                for row in grows:
                    await send(json.loads(row["payload"]))
                    global_last=row["event_id"]
                for cid,last in list(subscribed.items()):
                    rows=_CONN.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,last)).fetchall()
                    for row in rows:
                        obj=json.loads(row["payload"]); subscribed[cid]=obj["event_id"]; await send(obj)
            except Exception:
                pass
            await asyncio.sleep(.03)
    task=asyncio.create_task(poll())
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            cid=None
            try:
                x=json.loads(msg.data)
                if not isinstance(x,dict): raise ValueError()
                typ=x.get("type")
                if typ not in ("subscribe","resume"):
                    await send({"type":"error","error":"unknown type"}); continue
                cid=core.as_id(x.get("channel_id"))
                if cid is None:
                    await send({"type":"error","error":"invalid channel_id"}); continue
                c=core.get_channel(cid)
                if c["is_private"] and not core.is_ch_member(r["id"],cid):
                    await send({"type":"error","error":"forbidden","channel_id":cid}); continue
                if typ=="subscribe":
                    h=core.head(cid)
                    if cid not in subscribed: subscribed[cid]=h
                    await send({"type":"subscribed","channel_id":cid,"head_event_id":h})
                else:
                    since=x.get("since_event_id")
                    if not core.is_int(since):
                        await send({"type":"error","error":"invalid since_event_id","channel_id":cid}); continue
                    h=core.head(cid); earliest=max(1,h-999)
                    if since+1<earliest:
                        await send({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                        since=earliest-1
                    rows=_CONN.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,since)).fetchall()
                    subscribed[cid]=h
                    for row in rows:
                        await send(json.loads(row["payload"]))
                    await send({"type":"resumed","channel_id":cid,"head_event_id":h})
            except core.Failure as e:
                obj={"type":"error","error":e.message}
                if cid is not None: obj["channel_id"]=cid
                await send(obj)
            except Exception:
                obj={"type":"error","error":"invalid JSON"}
                if cid is not None: obj["channel_id"]=cid
                await send(obj)
    finally:
        task.cancel()
        ALL.discard(ws)
        _CONN.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,))
    return ws

async def notfound(request):return web.json_response({"error":"not found"},status=404)
def app():
    a=web.Application(middlewares=[mw],client_max_size=67108864); a.on_startup.append(on_startup); a.add_routes(api_auth.routes); a.add_routes(api_static.routes); a.add_routes(api_features.routes); a.add_routes(api_workspaces.routes); a.add_routes(api_channels.routes); a.add_routes(api_messages.routes); a.router.add_get("/api/health",health); a.router.add_get("/api/ws",ws_handler); a.router.add_get("/",index); a.router.add_route("*","/api/{tail:.*}",notfound); return a
if __name__=="__main__": web.run_app(app(),host="127.0.0.1",port=PORT)

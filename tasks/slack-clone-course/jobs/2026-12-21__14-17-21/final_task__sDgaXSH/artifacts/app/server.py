import os, json, traceback, sqlite3, asyncio
from aiohttp import web
from core import db, token_user, Failure
from api_auth import routes as auth_routes
from api_profiles import routes as profile_routes
from api_workspaces import routes as workspace_routes
from api_messages import routes as message_routes
from api_features import routes as feature_routes
from api_misc import routes as misc_routes
NODE_ID=int(os.environ.get("NODE_ID","0"))
PORT=int(os.environ.get("PORT","8000"))
async def mw(app, handler):
    async def wrapped(request):
        try:
            if request.path == "/api/health":
                return await handler(request)
            if request.path == "/" or request.path.startswith("/static/"):
                response = await handler(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            if request.path.startswith("/api/auth/register") or request.path.startswith("/api/auth/login"):
                return await handler(request)
            token=None
            h=request.headers.get("Authorization","")
            if h.lower().startswith("bearer "):
                token=h[7:].strip()
            if not token:
                token=request.query.get("token")
            c=db()
            try: user=token_user(c,token)
            finally: c.close()
            if user is None:
                return web.json_response({"error":"unauthorized"},status=401)
            request["user"]=user
            return await handler(request)
        except Failure as e:
            return web.json_response({"error":e.msg},status=e.status)
        except sqlite3.IntegrityError:
            return web.json_response({"error":"conflict"},status=409)
        except web.HTTPException as e:
            return web.json_response({"error":e.reason},status=e.status)
        except Exception as e:
            traceback.print_exc()
            return web.json_response({"error":"internal: "+repr(e)},status=500)
    return wrapped
async def health(request):
    return web.json_response({"status":"ok","node_id":NODE_ID})
async def ws_handler(request):
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    subs={}
    ws_user=int(request["user"]["id"])
    oc=db()
    try: oc.execute("INSERT OR REPLACE INTO online_users(user_id,updated_at) VALUES(?,strftime('%s','now'))",(ws_user,)); oc.commit()
    finally: oc.close()
    async def send_events():
        while not ws.closed:
            c=db()
            try:
                for cid,last in list(subs.items()):
                    rows=c.execute("SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,last)).fetchall()
                    for r in rows:
                        f=json.loads(r["payload"]); f.update({"type":r["kind"],"event_id":int(r["event_id"]),"channel_id":int(cid)})
                        await ws.send_json(f); subs[cid]=int(r["event_id"])
            finally: c.close()
            await asyncio.sleep(.08)
    task=asyncio.create_task(send_events())
    try:
        async for msg in ws:
            if msg.type==1:
                try:
                    data=json.loads(msg.data); cid=int(data.get("channel_id"))
                    c=db()
                    try:
                        ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
                        if not ch: continue
                        from api_messages import access
                        access(c,ch,int(request["user"]["id"]))
                        head=c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?",(cid,)).fetchone()["n"]
                        if data.get("type")=="subscribe":
                            subs[cid]=int(head); await ws.send_json({"type":"subscribed","channel_id":cid,"head_event_id":int(head)})
                        elif data.get("type")=="resume":
                            since=int(data.get("since_event_id",0))
                            replay=c.execute("SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,since)).fetchall()
                            for rr in replay:
                                ff=json.loads(rr["payload"]); ff.update({"type":rr["kind"],"event_id":int(rr["event_id"]),"channel_id":cid})
                                await ws.send_json(ff)
                            subs[cid]=int(head)
                            await ws.send_json({"type":"resumed","channel_id":cid,"head_event_id":int(head)})
                    finally:
                        c.close()
                except Exception: pass
    finally:
        task.cancel()
        oc=db()
        try: oc.execute("DELETE FROM online_users WHERE user_id=?",(ws_user,)); oc.commit()
        finally: oc.close()
    return ws
async def index(request):
    p="/app/static/index.html"
    if os.path.exists(p):
        return web.Response(text=open(p,encoding="utf8").read(),content_type="text/html",headers={"Cache-Control":"no-store"})
    return web.Response(text="<html><body>Huddle</body></html>",content_type="text/html")
def make_app():
    app=web.Application(middlewares=[mw], client_max_size=67108864)
    app.router.add_get("/api/health",health)
    app.router.add_get("/",index)
    app.router.add_static("/static", "/app/static", show_index=False)
    app.router.add_get("/api/ws",ws_handler)
    app.add_routes(auth_routes)
    app.add_routes(profile_routes)
    app.add_routes(workspace_routes)
    app.add_routes(message_routes)
    app.add_routes(feature_routes)
    app.add_routes(misc_routes)
    return app
if __name__=="__main__":
    web.run_app(make_app(),host="127.0.0.1",port=PORT)

import asyncio, json, os, re, secrets, traceback, uuid
from aiohttp import web
import sqlite3
from core import db, tx, fail, parse_body, now, user_obj, user_by_id, password_hash, new_token, AppFail, as_id, ON_COMMIT
NODE_ID=int(os.environ.get("NODE_ID","0"))
PORT=int(os.environ.get("PORT","8000"))
routes=web.RouteTableDef()
@web.middleware
async def mw(request, handler):
    if request.path.startswith("/api/") and request.path not in ("/api/health","/api/auth/register","/api/auth/login"):
        raw=request.headers.get("Authorization","")
        token=""
        if raw.lower().startswith("bearer "): token=raw[7:].strip()
        if not token: token=request.query.get("token","")
        row=db().execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone()
        if not row: return web.json_response({"error":"unauthorized"},status=401)
        request["user"]=row
    try:
        return await handler(request)
    except AppFail as e:
        return web.json_response({"error":e.msg},status=e.status)
    except sqlite3.IntegrityError:
        return web.json_response({"error":"conflict"},status=409)
    except web.HTTPException as e:
        return web.json_response({"error":e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({"error":"internal: "+repr(e)},status=500)
@routes.get("/api/health")
async def health(request):
    return web.json_response({"status":"ok","node_id":NODE_ID})
@routes.post("/api/auth/register")
async def register(request):
    b=await parse_body(request)
    u,p=b.get("username"),b.get("password")
    if not isinstance(u,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",u): fail(400,"invalid username")
    if not isinstance(p,str) or len(p)<8: fail(400,"invalid password")
    display=b.get("display_name",u)
    if not isinstance(display,str): fail(400,"invalid display_name")
    salt=secrets.token_hex(16)
    with tx() as c:
        cur=c.execute("INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",(u,display,salt,password_hash(p,salt),now()))
        uid=cur.lastrowid
        tok=new_token(); c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(tok,uid,now()))
    return web.json_response({"user":user_obj(user_by_id(uid)),"token":tok},status=201)
@routes.post("/api/auth/login")
async def login(request):
    b=await parse_body(request)
    u,p=b.get("username"),b.get("password")
    if not isinstance(u,str) or not isinstance(p,str): fail(400,"invalid credentials")
    row=db().execute("SELECT * FROM users WHERE username=?",(u,)).fetchone()
    if not row or password_hash(p,row["password_salt"])!=row["password_hash"]: fail(401,"invalid credentials")
    tok=new_token()
    with tx() as c: c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(tok,row["id"],now()))
    return web.json_response({"user":user_obj(row),"token":tok})
@routes.get("/api/auth/me")
async def me(request):
    return web.json_response({"user":user_obj(request["user"])})
@routes.get("/")
async def index(request):
    path="/app/static/index.html"
    if os.path.exists(path): return web.Response(text=open(path).read(),content_type="text/html")
    return web.Response(text="<html><body>Huddle</body></html>",content_type="text/html")
WS_CLIENTS={}
WAKE=asyncio.Event()
ALL_SOCKETS=set()
async def ws_tail():
    pos=db().execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]
    while True:
        try:
            rows=db().execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall()
            for row in rows:
                pos=row["seq"]
                frame=json.loads(row["payload"])
                if row["channel_id"]==0:
                    for state in list(WS_CLIENTS.values()):
                        await state["queue"].put(frame)
                for state in list(WS_CLIENTS.values()):
                    if row["channel_id"] in state["subs"] and row["event_id"]>state["subs"][row["channel_id"]]:
                        state["subs"][row["channel_id"]]=row["event_id"]
                        await state["queue"].put(frame)
        except Exception:
            pass
        try:
            await asyncio.wait_for(WAKE.wait(),timeout=0.1)
        except asyncio.TimeoutError:
            pass
        WAKE.clear()
async def ws_handler(request):
    uid=request["user"]["id"]
    conn_id=f"{NODE_ID}:{uuid.uuid4().hex}"
    with tx() as c:
        c.execute("INSERT INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,uid,NODE_ID))
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    queue=asyncio.Queue()
    state={"queue":queue,"subs":{}}
    WS_CLIENTS[id(ws)]=state
    ALL_SOCKETS.add(ws)
    async def writer():
        try:
            while True:
                await ws.send_json(await queue.get())
        finally:
            with tx() as c:
                c.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,))
    task=asyncio.create_task(writer())
    async def send_error(text,cid=None):
        frame={"type":"error","error":text}
        if cid is not None: frame["channel_id"]=cid
        await ws.send_json(frame)
    try:
        async for msg in ws:
            if msg.type!=web.WSMsgType.TEXT: continue
            try: data=json.loads(msg.data)
            except Exception:
                await send_error("invalid JSON"); continue
            if not isinstance(data,dict) or data.get("type") not in ("subscribe","resume"):
                await send_error("unknown type"); continue
            cid=as_id(data.get("channel_id"))
            if cid is None:
                await send_error("invalid channel_id"); continue
            ch=db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            if not ch:
                await send_error("unknown channel",cid); continue
            if ch["is_private"] and not db().execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone():
                await send_error("forbidden",cid); continue
            head=db().execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?",(cid,)).fetchone()["n"]
            if data["type"]=="subscribe":
                if cid not in state["subs"]: state["subs"][cid]=head
                await ws.send_json({"type":"subscribed","channel_id":cid,"head_event_id":head})
                continue
            since=data.get("since_event_id")
            if not isinstance(since,int) or isinstance(since,bool):
                await send_error("invalid since_event_id",cid); continue
            earliest=max(1,head-999)
            first=since+1
            if first<earliest:
                await ws.send_json({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                first=earliest
            rows=db().execute("SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>=? AND event_id<=? ORDER BY event_id",(cid,first,head)).fetchall()
            state["subs"][cid]=head
            for row in rows: await ws.send_str(row["payload"])
            await ws.send_json({"type":"resumed","channel_id":cid,"head_event_id":head})
    finally:
        WS_CLIENTS.pop(id(ws),None)
        task.cancel()
    return ws

import api_workspaces, api_channels, api_messages, api_features, api_static, notify
app=web.Application(middlewares=[mw],client_max_size=67108864)
app.add_routes(api_workspaces.routes)
app.add_routes(api_channels.routes)
app.add_routes(api_messages.routes)
app.add_routes(api_features.routes)
app.add_routes(api_static.routes)
app.add_routes(api_workspaces.routes)
app.add_routes(routes)
app.router.add_get("/api/ws",ws_handler)
async def startup(app):
    ON_COMMIT.append(notify.publish)
    notify.start(lambda: WAKE.set())
    with tx() as c:
        c.execute("DELETE FROM presence WHERE node_id=?",(NODE_ID,))
    app["ws_tail"]=asyncio.create_task(ws_tail())
async def cleanup(app):
    app["ws_tail"].cancel()
app.on_startup.append(startup)
app.on_cleanup.append(cleanup)
if __name__=="__main__":
    web.run_app(app,host="127.0.0.1",port=PORT)

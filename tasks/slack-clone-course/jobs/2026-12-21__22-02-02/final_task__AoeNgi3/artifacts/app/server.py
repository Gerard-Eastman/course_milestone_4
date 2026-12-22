import os, sys, json, asyncio, traceback, hashlib, secrets, re
from aiohttp import web, WSMsgType
from core import *
import notify
NODE_ID=int(os.environ.get("NODE_ID","0")); PORT=int(os.environ.get("PORT","8000"))
routes=web.RouteTableDef()
def json_response(data,status=200):
    return web.json_response(data,status=status)
@web.middleware
async def mw(request,handler):
    try:
        if request.method in ("POST","PATCH","PUT") and not request.content_type.startswith("multipart/"):
            request._body = await request.read()
        if request.path.startswith("/api/") and request.path!="/api/health" and request.path not in ("/api/auth/register","/api/auth/login"):
            token=request.headers.get("Authorization","")
            if token.lower().startswith("bearer "):
                token=token[7:].strip()
            elif request.path=="/api/ws":
                token=request.query.get("token","")
            else:
                token=""
            r=db().execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone()
            if not r: return json_response({"error":"unauthorized"},401)
            request["user"]=r
        return await handler(request)
    except AppError as e: return json_response({"error":e.msg},e.status)
    except web.HTTPException as e: return json_response({"error":e.reason},e.status)
    except Exception as e:
        traceback.print_exc()
        return json_response({"error":"internal: "+repr(e)},500)
@routes.get("/api/health")
async def health(request): return json_response({"status":"ok","node_id":NODE_ID})
def password_hash(password,salt):
    return hashlib.pbkdf2_hmac("sha256",password.encode(),salt,120000)
@routes.post("/api/auth/register")
async def register(request):
    b=parse_body(request); u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",u) or not isinstance(p,str) or len(p)<8: fail(400,"invalid registration")
    display=b.get("display_name",u)
    if not isinstance(display,str): fail(400,"invalid display_name")
    salt=secrets.token_bytes(16); token=secrets.token_urlsafe(24)
    with tx() as c:
        try:
            c.execute("INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",(u,display,salt,password_hash(p,salt),now()))
            uid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(token,uid,now()))
        except Exception as e:
            if "UNIQUE" in str(e): fail(409,"username already exists")
            raise
    return json_response({"user":user_obj(user_by_id(uid)),"token":token},201)
@routes.post("/api/auth/login")
async def login(request):
    b=parse_body(request); u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not isinstance(p,str): fail(400,"invalid login")
    r=db().execute("SELECT * FROM users WHERE username=?",(u,)).fetchone()
    if not r or not secrets.compare_digest(password_hash(p,r["password_salt"]),r["password_hash"]): fail(401,"invalid credentials")
    token=secrets.token_urlsafe(24)
    with tx() as c: c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(token,r["id"],now()))
    return json_response({"user":user_obj(r),"token":token})
@routes.get("/api/auth/me")
async def me(request): return json_response({"user":user_obj(request["user"])})
@routes.get("/")
async def index(request):
    path="/app/static/index.html"
    if os.path.exists(path): return web.Response(text=open(path).read(),content_type="text/html")
    return web.Response(text="<html><body>Huddle</body></html>",content_type="text/html")
WAKE=asyncio.Event()
LOCAL_SOCKETS=[]
ALL=[]
_presence_counter=0
try:
    with tx() as _x: _x.execute("DELETE FROM presence WHERE node_id=?",(NODE_ID,))
except Exception:
    pass
async def tail_loop():
    pos=db().execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]
    while True:
        try:
            rows=db().execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 200",(pos,)).fetchall()
            if rows:
                for r in rows:
                    pos=r["seq"]
                    try: frame=json.loads(r["payload"])
                    except Exception: continue
                    if r["channel_id"]==0:
                        for state in list(ALL):
                            await state["queue"].put(frame)
                    else:
                        for state in list(LOCAL_SOCKETS):
                            if r["channel_id"] in state["channels"] and frame["event_id"]>state["channels"][r["channel_id"]]:
                                state["channels"][r["channel_id"]]=frame["event_id"]
                                await state["queue"].put(frame)
            else:
                try: await asyncio.wait_for(WAKE.wait(),.1)
                except asyncio.TimeoutError: pass
                WAKE.clear()
        except Exception:
            await asyncio.sleep(.1)
async def ws_handler(request):
    global _presence_counter
    _presence_counter+=1
    conn_id=f"{NODE_ID}:{_presence_counter}:{secrets.token_hex(4)}"
    uid=request["user"]["id"]
    try:
        with tx() as _x:
            _x.execute("INSERT INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,uid,NODE_ID))
    except Exception:
        pass
    ws=web.WebSocketResponse(); await ws.prepare(request)
    state={"ws":ws,"queue":asyncio.Queue(),"channels":{},"conn_id":conn_id}
    LOCAL_SOCKETS.append(state)
    ALL.append(state)
    async def writer():
        while True:
            x=await state["queue"].get()
            await ws.send_json(x)
    wt=asyncio.create_task(writer())
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            cid=None
            try:
                x=json.loads(msg.data)
                if not isinstance(x,dict): raise ValueError()
                typ=x.get("type"); cid=as_id(x.get("channel_id"))
                if typ not in ("subscribe","resume") or cid is None:
                    raise AppError(400,"invalid websocket frame")
                c=get_channel(cid)
                uid=request["user"]["id"]
                if not can_reach(c,uid):
                    raise AppError(403,"forbidden")
                h=head(cid)
                if typ=="subscribe":
                    if cid not in state["channels"]: state["channels"][cid]=h
                    await state["queue"].put({"type":"subscribed","channel_id":cid,"head_event_id":h})
                else:
                    k=x.get("since_event_id")
                    if not is_int(k): raise AppError(400,"invalid since_event_id")
                    earliest=max(1,h-999)
                    if k+1<earliest: await state["queue"].put({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                    rows=db().execute("SELECT payload FROM events WHERE channel_id=? AND event_id>=? ORDER BY event_id",(cid,max(k+1,earliest))).fetchall()
                    state["channels"][cid]=h
                    for r in rows: await state["queue"].put(json.loads(r["payload"]))
                    await state["queue"].put({"type":"resumed","channel_id":cid,"head_event_id":h})
            except AppError as e:
                out={"type":"error","error":e.msg}
                if cid is not None: out["channel_id"]=cid
                await state["queue"].put(out)
            except Exception:
                out={"type":"error","error":"invalid websocket frame"}
                if cid is not None: out["channel_id"]=cid
                await state["queue"].put(out)
    finally:
        if state in LOCAL_SOCKETS:
            LOCAL_SOCKETS.remove(state)
        if state in ALL:
            ALL.remove(state)
        try:
            with tx() as _x: _x.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,))
        except Exception:
            pass
        wt.cancel()
    return ws

import sys as _sys
_sys.modules["server"] = _sys.modules[__name__]
import api_workspaces, api_channels, api_messages
import api_features, api_static
async def start_tail(app):
    app["tail_task"]=asyncio.create_task(tail_loop())
    app["notify_tasks"]=notify.start(WAKE.set)
    ON_COMMIT.append(WAKE.set)
    ON_COMMIT.append(notify.publish)
def make_app():
    app=web.Application(middlewares=[mw], client_max_size=67108864); app.add_routes(routes); app.router.add_get("/api/ws",ws_handler)
    app.on_startup.append(start_tail)
    return app
if __name__=="__main__": web.run_app(make_app(),host="127.0.0.1",port=PORT)

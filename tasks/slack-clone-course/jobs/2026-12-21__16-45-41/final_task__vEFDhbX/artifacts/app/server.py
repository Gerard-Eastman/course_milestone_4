import os, json, traceback, hashlib, secrets, re, asyncio
from aiohttp import web, WSMsgType
import core
import api_workspaces
import api_channels
import api_messages
import api_profiles
import api_features
import api_static
NODE_ID=int(os.getenv("NODE_ID","0"))
PORT=int(os.getenv("PORT","8000"))
routes=web.RouteTableDef()
PUBLIC={"/api/health","/api/auth/register","/api/auth/login"}
def response(data,status=200):
    return web.json_response(data,status=status)
@web.middleware
async def mw(req, handler):
    try:
        if req.path.startswith("/api/") and req.path not in PUBLIC:
            token=req.headers.get("Authorization","")
            if token.lower().startswith("bearer "): token=token[7:].strip()
            else: token=req.query.get("token","") if req.path=="/api/ws" else ""
            if not token: return response({"error":"unauthorized"},401)
            c=core.db(); row=c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone(); c.close()
            if not row: return response({"error":"unauthorized"},401)
            req["user"]=row; req["token"]=token
        return await handler(req)
    except core.Failure as e:
        return response({"error":e.msg},e.status)
    except web.HTTPException as e:
        return response({"error":e.reason or "error"},e.status)
    except Exception as e:
        traceback.print_exc()
        return response({"error":"internal: "+repr(e)},500)
@routes.get("/api/health")
async def health(req):
    return response({"status":"ok","node_id":NODE_ID})
@routes.post("/api/auth/register")
async def register(req):
    b=await core.parse_body(req); u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",u) or not isinstance(p,str) or len(p)<8: core.fail(400,"invalid registration")
    name=b.get("display_name",u)
    if not isinstance(name,str): core.fail(400,"invalid display_name")
    salt=secrets.token_bytes(16); ph=hashlib.pbkdf2_hmac("sha256",p.encode(),salt,120000)
    c=core.db()
    try:
        with core.tx(c):
            t=core.now(); c.execute("INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",(u,name,salt,ph,t)); uid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            tok=secrets.token_urlsafe(24); c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(tok,uid,t)); r=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
        return response({"user":core.user_obj(r),"token":tok},201)
    except Exception as e:
        if "UNIQUE" in str(e): core.fail(409,"username already exists")
        raise
    finally: c.close()
@routes.post("/api/auth/login")
async def login(req):
    b=await core.parse_body(req); u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not isinstance(p,str): core.fail(400,"invalid login")
    c=core.db(); r=c.execute("SELECT * FROM users WHERE username=?",(u,)).fetchone()
    if not r or not isinstance(p,str) or hashlib.pbkdf2_hmac("sha256",p.encode(),r["password_salt"],120000)!=r["password_hash"]: c.close(); core.fail(401,"invalid credentials")
    tok=secrets.token_urlsafe(24); c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(tok,r["id"],core.now())); c.close()
    return response({"user":core.user_obj(r),"token":tok})
@routes.get("/api/auth/me")
async def me(req): return response({"user":core.user_obj(req["user"])})
@routes.get("/api/users/{id:[0-9]+}")
async def get_user(req):
    c=core.db(); r=c.execute("SELECT * FROM users WHERE id=?",(int(req.match_info["id"]),)).fetchone(); c.close()
    if not r: core.fail(404,"user not found")
    return response({"user":core.user_obj(r)})
LOCAL_WS=[]
ALL=[]
async def event_tailer(app):
    c=core.db(); pos=int(c.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]); c.close()
    while True:
        try:
            c=core.db(); rows=c.execute("SELECT seq,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall(); c.close()
            for row in rows:
                pos=int(row["seq"]); frame=json.loads(row["payload"]); cid=int(frame.get("channel_id",0))
                if cid==0:
                    for item in list(ALL):
                        if not item["ws"].closed:
                            await item["queue"].put(frame)
                    continue
                for item in list(LOCAL_WS):
                    if cid in item["subs"] and int(frame.get("event_id",0))>item["last"].get(cid,0):
                        await item["queue"].put(frame); item["last"][cid]=int(frame["event_id"])
            await asyncio.sleep(.05)
        except asyncio.CancelledError: return
        except Exception: await asyncio.sleep(.1)

async def start_events(app):
    app["event_task"]=asyncio.create_task(event_tailer(app))
async def stop_events(app):
    app["event_task"].cancel()

def ws_error(text,cid=None):
    x={"type":"error","error":text}
    if cid is not None: x["channel_id"]=int(cid)
    return x

@routes.get("/api/ws")
async def ws_handler(req):
    if "user" not in req: return response({"error":"unauthorized"},401)
    ws=web.WebSocketResponse(); await ws.prepare(req)
    queue=asyncio.Queue(); item={"ws":ws,"queue":queue,"subs":set(),"last":{}}
    conn_id=str(NODE_ID)+":"+str(id(ws))
    pc=core.db()
    try:
        pc.execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,req["user"]["id"],NODE_ID))
    finally: pc.close()
    LOCAL_WS.append(item); ALL.append(item)
    async def writer():
        while True:
            frame=await queue.get()
            if ws.closed: return
            await ws.send_json(frame)
    wt=asyncio.create_task(writer())
    try:
        async for msg in ws:
            if msg.type==WSMsgType.PING:
                await ws.pong(); continue
            if msg.type!=WSMsgType.TEXT: break
            try: x=json.loads(msg.data)
            except Exception:
                await ws.send_json(ws_error("invalid JSON")); continue
            if not isinstance(x,dict):
                await ws.send_json(ws_error("invalid frame")); continue
            typ=x.get("type"); cid=core.as_id(x.get("channel_id"))
            if typ not in ("subscribe","resume"):
                await ws.send_json(ws_error("unknown type",cid)); continue
            if cid is None:
                await ws.send_json(ws_error("invalid channel_id")); continue
            c=core.db(); q=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            if not q:
                c.close(); await ws.send_json(ws_error("unknown channel",cid)); continue
            member=bool(c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,req["user"]["id"])).fetchone())
            public=not q["is_private"] and not q["is_dm"]
            allowed=member or public
            if not allowed:
                c.close(); await ws.send_json(ws_error("forbidden",cid)); continue
            head=core.head(c,cid)
            if typ=="subscribe":
                new=cid not in item["subs"]; item["subs"].add(cid)
                if new: item["last"][cid]=head
                await ws.send_json({"type":"subscribed","channel_id":cid,"head_event_id":head})
            else:
                since=x.get("since_event_id")
                if not core.is_int(since):
                    c.close(); await ws.send_json(ws_error("invalid since_event_id",cid)); continue
                earliest=max(1,head-999)
                item["subs"].add(cid)
                if since+1<earliest: await ws.send_json({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                rows=c.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>=? AND event_id<=? ORDER BY event_id",(cid,max(earliest,since+1),head)).fetchall()
                item["last"][cid]=head; c.close()
                for row in rows: await ws.send_json(json.loads(row["payload"]))
                await ws.send_json({"type":"resumed","channel_id":cid,"head_event_id":head})
    finally:
        if item in LOCAL_WS: LOCAL_WS.remove(item)
        if item in ALL: ALL.remove(item)
        pc=core.db(); pc.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,)); pc.close()
        wt.cancel()
    return ws
async def index(req):
    path="/app/static/index.html"
    if os.path.exists(path): return web.Response(text=open(path).read(),content_type="text/html")
    return web.Response(text="<html><body>Huddle</body></html>",content_type="text/html")
app=web.Application(middlewares=[mw],client_max_size=67108864)
app.add_routes(routes)
app.add_routes(api_workspaces.routes)
app.add_routes(api_channels.routes)
app.add_routes(api_messages.routes)
app.add_routes(api_profiles.routes)
app.add_routes(api_features.routes)
app.add_routes(api_static.routes)
app.router.add_get("/",index)
app.on_startup.append(start_events)
app.on_cleanup.append(stop_events)
if __name__=="__main__":
    web.run_app(app,host="127.0.0.1",port=PORT)

@routes.patch("/api/users/me")
async def patch_me(req):
    b=await core.parse_body(req); allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    c=core.db(); uid=req["user"]["id"]; vals={}
    for k in allowed:
        if k in b:
            if not isinstance(b[k],str) or len(b[k])>250: c.close(); core.fail(400,"invalid profile")
            vals[k]=b[k]
    if "timezone" in vals and not vals["timezone"]: c.close(); core.fail(400,"invalid timezone")
    if vals:
        with core.tx(c):
            for k,v in vals.items(): c.execute("UPDATE users SET "+k+"=? WHERE id=?",(v,uid))
    r=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone(); c.close()
    return response({"user":core.user_obj(r)})

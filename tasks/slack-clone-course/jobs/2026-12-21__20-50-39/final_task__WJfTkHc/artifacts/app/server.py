import os, json, sqlite3, traceback, asyncio, base64, re
from aiohttp import web, WSMsgType
from core import *
import core
import api_workspaces, api_channels, api_messages, api_features, api_static
import notify

NODE_ID=int(os.environ.get("NODE_ID","0"))
PORT=int(os.environ.get("PORT","8000"))

@web.middleware
async def mw(request, handler):
    try:
        if request.path == "/api/health" or request.path == "/" or request.path.startswith("/static/"):
            return await handler(request)
        if request.path.startswith("/api/auth/register") or request.path.startswith("/api/auth/login"):
            return await handler(request)
        token=None
        h=request.headers.get("Authorization","")
        if h.lower().startswith("bearer "):
            token=h[7:].strip()
        if not token and request.query.get("token"):
            token=request.query["token"]
        if not token:
            return response({"error":"authentication required"},401)
        c=db()
        u=c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone()
        c.close()
        if not u: return response({"error":"invalid token"},401)
        request["user"]=u
        return await handler(request)
    except AppError as e:
        return response({"error":e.message},e.status)
    except sqlite3.IntegrityError:
        return response({"error":"conflict"},409)
    except web.HTTPException as e:
        return response({"error":e.reason},e.status)
    except Exception as e:
        traceback.print_exc()
        return response({"error":"internal: "+repr(e)},500)

@routes.get("/api/health")
async def health(request):
    return response({"status":"ok","node_id":NODE_ID})

@routes.post("/api/auth/register")
async def register(request):
    b=await parse_body(request)
    u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",u):
        fail(400,"invalid username")
    if not isinstance(p,str) or len(p)<8: fail(400,"invalid password")
    d=b.get("display_name",u)
    if not isinstance(d,str): fail(400,"invalid display_name")
    salt=os.urandom(16); ph=password_hash(p,salt); token=new_token(); t=now()
    with tx() as c:
        cur=c.execute("INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",(u,d,salt,ph,t))
        uid=cur.lastrowid
        c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(token,uid))
        row=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    return response({"user":user_obj(row),"token":token},201)

@routes.post("/api/auth/login")
async def login(request):
    b=await parse_body(request)
    u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not isinstance(p,str): fail(400,"invalid credentials")
    c=db(); row=c.execute("SELECT * FROM users WHERE username=?",(u,)).fetchone(); c.close()
    if not row or not isinstance(p,str) or password_hash(p,row["password_salt"])!=row["password_hash"]:
        fail(401,"invalid credentials")
    token=new_token()
    with tx() as c: c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(token,row["id"]))
    return response({"user":user_obj(row),"token":token})

@routes.get("/api/auth/me")
async def me(request):
    return response({"user":user_obj(request["user"])})

@routes.get("/")
async def index(request):
    path="/app/static/index.html"
    if os.path.exists(path): return web.Response(text=open(path).read(),content_type="text/html")
    return web.Response(text="<html><body>Huddle</body></html>",content_type="text/html")

CLIENTS=[]
PRESENCE_COUNTER=0

async def ws_handler(request):
    token=request.query.get("token","")
    c=db(); u=c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone(); c.close()
    if not u: return response({"error":"invalid token"},401)
    global PRESENCE_COUNTER
    PRESENCE_COUNTER+=1
    conn_id=str(NODE_ID)+":"+str(PRESENCE_COUNTER)
    with tx() as pc:
        pc.execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,u["id"],NODE_ID))
    sock=web.WebSocketResponse(); await sock.prepare(request)
    queue=asyncio.Queue(); subs={}
    item=(queue,subs); CLIENTS.append(item)
    async def writer():
        while True:
            frame=await queue.get()
            if frame is None: return
            try: await sock.send_str(json.dumps(frame,separators=(",",":")))
            except Exception: return
    wt=asyncio.create_task(writer())
    def err(text,cid=None):
        x={"type":"error","error":text}
        if cid is not None: x["channel_id"]=cid
        return x
    try:
        async for msg in sock:
            if msg.type!=WSMsgType.TEXT: continue
            try: data=json.loads(msg.data)
            except Exception:
                await queue.put(err("invalid JSON")); continue
            if not isinstance(data,dict) or data.get("type") not in ("subscribe","resume"):
                await queue.put(err("unknown type")); continue
            typ=data["type"]; cid=as_id(data.get("channel_id"))
            if cid is None:
                await queue.put(err("invalid channel_id")); continue
            c=db(); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            if not ch:
                c.close(); await queue.put(err("unknown channel",cid)); continue
            if not can_reach(c,cid,u["id"]):
                c.close(); await queue.put(err("forbidden",cid)); continue
            h=head(c,cid)
            if typ=="subscribe":
                if cid not in subs: subs[cid]=h
                else: subs[cid]=subs[cid]
                c.close()
                await queue.put({"type":"subscribed","channel_id":cid,"head_event_id":h})
            else:
                since=data.get("since_event_id")
                if not is_int(since):
                    c.close(); await queue.put(err("invalid since_event_id",cid)); continue
                earliest=max(1,h-999)
                subs[cid]=h
                rows=c.execute("SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>=? ORDER BY event_id",(cid, max(earliest,since+1))).fetchall()
                c.close()
                if since+1<earliest: await queue.put({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                for row in rows:
                    try: await queue.put(json.loads(row["payload"]))
                    except Exception: pass
                await queue.put({"type":"resumed","channel_id":cid,"head_event_id":h})
    finally:
        if item in CLIENTS:
            CLIENTS.remove(item)
        with tx() as pc:
            pc.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,))
        await queue.put(None)
        wt.cancel()
    return sock

WAKE=asyncio.Event()
async def tail_loop():
    c=db(); row=c.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone(); pos=row["n"]; c.close()
    while True:
        try:
            c=db(); rows=c.execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall(); c.close()
            for r in rows:
                pos=r["seq"]
                try: frame=json.loads(r["payload"])
                except Exception: continue
                for queue,subs in list(CLIENTS):
                    cid=r["channel_id"]
                    if cid==0:
                        await queue.put(frame)
                    elif cid in subs and subs[cid] < r["event_id"]:
                        subs[cid]=r["event_id"]
                        await queue.put(frame)
            try: await asyncio.wait_for(WAKE.wait(),.1)
            except asyncio.TimeoutError: pass
            WAKE.clear()
        except asyncio.CancelledError: return
        except Exception:
            await asyncio.sleep(.1)

async def on_startup(app):
    app["tailer"]=asyncio.create_task(tail_loop())
    app["notify_tasks"]=notify.start(WAKE.set)
    core.ON_COMMIT.extend([WAKE.set,notify.publish])

async def on_cleanup(app):
    tasks=[app.get("tailer")]+list(app.get("notify_tasks",()))
    tasks=[t for t in tasks if t]
    for task in tasks: task.cancel()
    if tasks:
        await asyncio.gather(*tasks,return_exceptions=True)

app=web.Application(middlewares=[mw],client_max_size=67108864)
app.on_startup.append(on_startup)
app.on_cleanup.append(on_cleanup)
app.add_routes(routes)
app.router.add_get("/api/ws",ws_handler)

if __name__=="__main__":
    web.run_app(app,host="127.0.0.1",port=PORT,access_log=None)

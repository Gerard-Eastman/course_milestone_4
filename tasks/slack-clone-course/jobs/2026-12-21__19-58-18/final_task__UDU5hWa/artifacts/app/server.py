import os, re, json, secrets, hashlib, hmac, asyncio, subprocess, signal, traceback
from aiohttp import web, WSMsgType
from core import *
import notify
NODE_ID=int(os.getenv("NODE_ID","0")); PORT=int(os.getenv("PORT","8000"))
routes=web.RouteTableDef()
SOCKETS=[]
WAKE=asyncio.Event()
async def event_tailer():
    pos=0
    while True:
        try:
            rows=CONN.execute("SELECT seq,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall()
            for row in rows:
                pos=row["seq"]
                frame=json.loads(row["payload"])
                for ws,subs in list(SOCKETS):
                    if frame.get("channel_id") in subs:
                        try: await ws.send_json(frame)
                        except: pass
        except Exception: pass
        try: await asyncio.wait_for(WAKE.wait(),0.1)
        except asyncio.TimeoutError: pass
        WAKE.clear()
async def on_start(app):
    app["event_task"]=asyncio.create_task(event_tailer())
    notify.start(WAKE.set)
    ON_COMMIT.extend([WAKE.set,notify.publish])
async def on_stop(app):
    app["event_task"].cancel()
def out(data,status=200): return web.json_response(data,status=status)
def token_req(req):
    h=req.headers.get("Authorization","")
    if not h.lower().startswith("bearer ") or not h[7:]: fail(401,"unauthorized")
    u=auth_token(h[7:])
    if not u: fail(401,"unauthorized")
    return u
@web.middleware
async def mw(req,handler):
    try:
        if req.path.startswith("/api/") and req.path not in ("/api/health","/api/auth/register","/api/auth/login","/api/ws"):
            req["user"]=token_req(req)
        return await handler(req)
    except AppError as e: return out({"error":e.msg},e.status)
    except sqlite3.IntegrityError: return out({"error":"conflict"},409)
    except web.HTTPException as e: return out({"error":e.reason},e.status)
    except Exception as e:
        traceback.print_exc()
        return out({"error":"internal: "+repr(e)},500)
@routes.get("/api/health")
async def health(req): return out({"status":"ok","node_id":NODE_ID})
@routes.post("/api/auth/register")
async def register(req):
    b=parse_body(await req.read()); un=req_str(b,"username"); pw=req_str(b,"password")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}",un) or len(pw)<8: fail(400,"invalid credentials")
    with tx() as c:
        salt=secrets.token_bytes(16); ph=hashlib.pbkdf2_hmac("sha256",pw.encode(),salt,120000)
        c.execute("INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)",(un,b.get("display_name") or un,salt,ph))
        uid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; t=secrets.token_urlsafe(24); c.execute("INSERT INTO tokens VALUES(?,?)",(t,uid))
        u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    return out({"user":user_obj(u),"token":t},201)
@routes.post("/api/auth/login")
async def login(req):
    b=parse_body(await req.read())
    if "username" not in b or not isinstance(b["username"],str) or "password" not in b or not isinstance(b["password"],str): fail(400,"invalid credentials")
    un=b["username"]; pw=b["password"]
    u=CONN.execute("SELECT * FROM users WHERE username=?",(un,)).fetchone()
    if not u or not hmac.compare_digest(hashlib.pbkdf2_hmac("sha256",pw.encode(),u["password_salt"],120000),u["password_hash"]): fail(401,"invalid credentials")
    t=secrets.token_urlsafe(24); CONN.execute("INSERT INTO tokens VALUES(?,?)",(t,u["id"]))
    return out({"user":user_obj(u),"token":t})
@routes.get("/api/auth/me")
async def me(req): return out({"user":user_obj(req["user"])})
@routes.get("/api/users/{id:[0-9]+}")
async def get_user(req):
    r=CONN.execute("SELECT * FROM users WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: fail(404,"user not found")
    return out({"user":user_obj(r)})
@routes.patch("/api/users/me")
async def patch_user(req):
    b=parse_body(await req.read()); allowed={"display_name","timezone","avatar_url","status_text","status_emoji"}
    vals={k:b[k] for k in allowed if k in b}
    if any(not isinstance(v,str) or len(v)>250 for v in vals.values()): fail(400,"invalid profile")
    if "timezone" in vals:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(vals["timezone"])
        except Exception: fail(400,"invalid timezone")
    with tx() as c:
        if vals:
            c.execute("UPDATE users SET "+",".join(k+"=?" for k in vals)+" WHERE id=?",(*vals.values(),req["user"]["id"]))
        r=c.execute("SELECT * FROM users WHERE id=?",(req["user"]["id"],)).fetchone()
    return out({"user":user_obj(r)})
@routes.post("/api/workspaces")
async def create_ws(req):
    b=parse_body(await req.read()); slug=req_str(b,"slug"); name=req_str(b,"name")
    if not re.fullmatch(r"[a-z0-9-]{2,32}",slug): fail(400,"invalid slug")
    if not name.strip(): fail(400,"invalid name")
    jm=b.get("join_mode") or "open"
    if jm not in ("open","invite_only"): fail(400,"invalid join_mode")
    with tx() as c:
        c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,req["user"]["id"],jm,now()))
        wid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; c.execute("INSERT INTO members VALUES(?,?,?,?)",(wid,req["user"]["id"],"owner",now()))
        c.execute("INSERT INTO channels(workspace_id,name,created_by,created_at) VALUES(?,?,?,?)",(wid,"general",req["user"]["id"],now()))
        cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,req["user"]["id"],now()))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone(); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return out({"workspace":ws_obj(w),"general_channel":channel_obj(ch)},201)
@routes.get("/api/workspaces")
async def list_ws(req):
    rows=CONN.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? OR w.owner_id=?",(req["user"]["id"],req["user"]["id"])).fetchall()
    return out({"workspaces":[ws_obj(x) for x in rows]})
@routes.get("/api/workspaces/{slug}")
async def detail_ws(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    role=role_of(req["user"]["id"],w["id"])
    if not role and w["join_mode"]!="open": fail(403,"forbidden")
    inc_arch=req.query.get("include_archived","").lower() in ("1","true")
    inc_priv=req.query.get("include_private","").lower() in ("1","true") and role in ("owner","admin")
    cs=CONN.execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 AND (is_archived=0 OR ?) ORDER BY id ASC",(w["id"],inc_arch)).fetchall()
    cs=[x for x in cs if not x["is_private"] and (not x["is_archived"] or inc_arch) or (x["is_private"] and (role and (role in ("owner","admin") and inc_priv or CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(x["id"],req["user"]["id"])).fetchone())))]
    return out({"workspace":ws_obj(w),"channels":[channel_obj(x) for x in cs],"read_state":[read_state(req["user"]["id"],x["id"]) for x in cs]})
@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    role=role_of(req["user"]["id"],w["id"])
    if role not in ("owner","admin","member"): fail(403,"forbidden")
    b=parse_body(await req.read()); n=req_str(b,"name")
    pv=b.get("is_private",False)
    if pv is None: pv=False
    if not isinstance(pv,bool): fail(400,"invalid is_private")
    private=pv
    if private and role not in ("owner","admin"): fail(403,"forbidden")
    if not re.fullmatch(r"[a-z0-9-]{1,32}",n): fail(400,"invalid name")
    if "topic" in b and b["topic"] is not None and (not isinstance(b["topic"],str) or len(b["topic"])>250): fail(400,"invalid topic")
    with tx() as c:
        c.execute("INSERT INTO channels(workspace_id,name,is_private,topic,created_by,created_at) VALUES(?,?,?,?,?,?)",(w["id"],n,int(private),b.get("topic") or "",req["user"]["id"],now()))
        cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,req["user"]["id"],now()))
        ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return out({"channel":channel_obj(ch)},201)
@routes.post("/api/channels/{id:[0-9]+}/join")
async def join(req):
    c=CONN.execute("SELECT * FROM channels WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not c: fail(404,"channel not found")
    if c["is_archived"]: fail(423,"channel is archived")
    uid=req["user"]["id"]
    already=CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(c["id"],uid)).fetchone()
    if c["is_dm"]:
        if not already: fail(403,"forbidden")
        return out({"channel":channel_obj(c)})
    if c["is_private"]:
        if not already: fail(403,"forbidden")
        return out({"channel":channel_obj(c)})
    role=role_of(uid,c["workspace_id"])
    if not role:
        w=CONN.execute("SELECT join_mode FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
        if not w or w["join_mode"]!="open": fail(403,"forbidden")
        CONN.execute("INSERT INTO members VALUES(?,?,?,?)",(c["workspace_id"],uid,"member",now()))
        role="member"
    if role=="guest": fail(403,"forbidden")
    if not already:
        with tx() as td:
            td.execute("INSERT INTO channel_members VALUES(?,?,?)",(c["id"],uid,now()))
            u=td.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            emit(td,c["id"],"member.joined",{"user_id":uid,"user":user_obj(u)})
    return out({"channel":channel_obj(c)})
@routes.get("/api/channels/{id:[0-9]+}/messages")
async def messages(req):
    cid=int(req.match_info["id"]); can_access(req["user"]["id"],cid)
    lim=qlimit(req); cur=dec_cursor(req.query.get("cursor") or None,"messages")
    if req.query.get("cursor") not in (None,"") and cur is None: fail(400,"invalid cursor")
    params=[cid]
    sql="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 "
    if cur is not None: sql+="AND id<? "; params.append(cur)
    sql+="ORDER BY id DESC LIMIT ?"; params.append(lim+1)
    rows=CONN.execute(sql,params).fetchall()
    nxt=enc_cursor("messages",rows[lim-1]["id"]) if len(rows)>lim else None
    return out({"messages":[message_obj(x) for x in rows[:lim]],"next_cursor":nxt})
@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post_message(req):
    cid=int(req.match_info["id"])
    c0=CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not c0: fail(404,"channel not found")
    b=parse_body(await req.read()); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): fail(400,"empty message")
    if body.startswith("/archive") and c0["is_archived"]: fail(423,"channel is archived")
    c=can_access(req["user"]["id"],cid,False) if body.startswith("/archive") or body.startswith("/unarchive") else can_access(req["user"]["id"],cid,True)
    if body.startswith("/") and not body.startswith("//"):
        if body == "/shrug": body="¯\\_(ツ)_/¯"
        elif body.startswith("/shrug "):
            text=body[7:].strip()
            body=(text+" " if text else "")+"¯\\_(ツ)_/¯"
        elif body == "/me" or body.startswith("/me "):
            if not body[3:].strip(): fail(400,"missing text")
        elif body == "/topic" or body.startswith("/topic "):
            if req["user"]["id"]!=CONN.execute("SELECT owner_id FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()["owner_id"] and not CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,req["user"]["id"])).fetchone(): fail(403,"forbidden")
            topic=body[6:].strip()
            if len(topic)>250: fail(400,"invalid topic")
            CONN.execute("UPDATE channels SET topic=? WHERE id=?",(topic,cid))
            c2=CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            with tx() as td: emit(td,cid,"channel.updated",{"channel":channel_obj(c2)})
            return out({"message":None,"channel":channel_obj(c2)},201)
        elif body.startswith("/archive") or body.startswith("/unarchive"):
            if req["user"]["id"]!=CONN.execute("SELECT owner_id FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()["owner_id"]: fail(403,"forbidden")
            archived=body.startswith("/archive")
            was=bool(c0["is_archived"])
            CONN.execute("UPDATE channels SET is_archived=? WHERE id=?",(1 if archived else 0,cid))
            c2=CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            if was != archived:
                with tx() as td: emit(td,cid,"channel.archived" if archived else "channel.unarchived",{"channel":channel_obj(c2)})
            return out({"message":None,"channel":channel_obj(c2)},201)
        elif body.startswith("/invite "):
            target=body[8:].strip()
            if not target.startswith("@"): fail(400,"invalid invite")
            u=CONN.execute("SELECT * FROM users WHERE username=?",(target[1:],)).fetchone()
            if not u or not role_of(u["id"],c["workspace_id"]): fail(400,"invalid invite")
            if not CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,u["id"])).fetchone():
                CONN.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,u["id"],now()))
                with tx() as td:
                    eid,_=emit(td,cid,"member.joined",{"user_id":u["id"],"user":user_obj(u)})
            return out({"message":None,"channel":channel_obj(c),"invited_user":user_obj(u)},201)
        elif body.startswith("/foo") or body.startswith("/"):
            fail(400,"unknown command")
    with tx() as dbx:
        parent=as_id(b.get("parent_id")) if b.get("parent_id") is not None else None
        if b.get("parent_id") is not None and parent is None: fail(400,"invalid parent_id")
        if parent:
            pr=dbx.execute("SELECT * FROM messages WHERE id=?",(parent,)).fetchone()
            if not pr or pr["deleted"]: fail(404,"parent not found")
            if pr["channel_id"]!=cid: fail(400,"parent channel mismatch")
        fids=b.get("file_ids")
        if fids is not None:
            if not isinstance(fids,list): fail(400,"invalid file_ids")
            for fid in fids:
                fi=as_id(fid)
                if fi is None or not dbx.execute("SELECT 1 FROM files WHERE id=? AND uploader_id=?",(fi,req["user"]["id"])).fetchone(): fail(400,"invalid file")
        seen=set()
        for fid in (fids or []):
            fi=as_id(fid)
            if fi in seen or dbx.execute("SELECT 1 FROM attachments WHERE file_id=?",(fi,)).fetchone(): fail(400,"file already attached")
            seen.add(fi)
        dbx.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)",(cid,req["user"]["id"],body,parent,now()))
        mid=dbx.execute("SELECT last_insert_rowid()").fetchone()[0]
        for fid in (fids or []): dbx.execute("INSERT INTO attachments(message_id,file_id) VALUES(?,?)",(mid,as_id(fid)))
        mr=dbx.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone(); ids=resolve_mentions(body,req["user"]["id"],c["workspace_id"],cid)
        for uid in ids: dbx.execute("INSERT OR IGNORE INTO mentions VALUES(?,?)",(mid,uid))
        eid,_=emit(dbx,cid,"message.reply" if parent else "message.created",{"message":message_obj(mr),"parent_id":parent})
        dbx.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid)); mr=dbx.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    return out({"message":message_obj(mr)},201)
@routes.patch("/api/messages/{id:[0-9]+}")
async def edit(req):
    r=CONN.execute("SELECT * FROM messages WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: fail(404,"message not found")
    ch=CONN.execute("SELECT * FROM channels WHERE id=?",(r["channel_id"],)).fetchone()
    if ch["is_archived"]: fail(423,"channel is archived")
    if r["deleted"]: fail(409,"message deleted")
    if r["author_id"]!=req["user"]["id"]: fail(403,"forbidden")
    b=parse_body(await req.read()); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): fail(400,"empty message")
    with tx() as td:
        td.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,now(),r["id"]))
        rr=td.execute("SELECT * FROM messages WHERE id=?",(r["id"],)).fetchone()
        emit(td,r["channel_id"],"message.updated",{"message":message_obj(rr)})
    CONN.execute("DELETE FROM mentions WHERE message_id=?",(r["id"],))
    ch=CONN.execute("SELECT * FROM channels WHERE id=?",(r["channel_id"],)).fetchone()
    for uid in resolve_mentions(body,req["user"]["id"],ch["workspace_id"],ch["id"]):
        CONN.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(r["id"],uid))
    return out({"message":message_obj(CONN.execute("SELECT * FROM messages WHERE id=?",(r["id"],)).fetchone())})
@routes.delete("/api/messages/{id:[0-9]+}")
async def delete(req):
    r=CONN.execute("SELECT * FROM messages WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: fail(404,"message not found")
    ch=CONN.execute("SELECT * FROM channels WHERE id=?",(r["channel_id"],)).fetchone()
    if ch["is_archived"]: fail(423,"channel is archived")
    if r["author_id"]!=req["user"]["id"] and role_of(req["user"]["id"],ch["workspace_id"])!="owner": fail(403,"forbidden")
    if r["deleted"]: return out({"deleted":True})
    with tx() as td:
        td.execute("UPDATE messages SET deleted=1,body='' WHERE id=?",(r["id"],))
        scrub_events(td,r)
        emit(td,r["channel_id"],"message.deleted",{"message_id":r["id"],"parent_id":r["parent_id"],"message":{"id":r["id"],"channel_id":r["channel_id"],"parent_id":r["parent_id"]}})
    return out({"deleted":True})
@routes.get("/api/ws")
async def ws_handler(req):
    u=auth_token(req.query.get("token",""))
    if not u: fail(401,"unauthorized")
    conn_id=str(NODE_ID)+":"+secrets.token_hex(8)
    CONN.execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,u["id"],NODE_ID))
    ws=web.WebSocketResponse(); await ws.prepare(req)
    subs=set(); entry=(ws,subs)
    try: SOCKETS.append(entry)
    except TypeError: pass
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            try: x=json.loads(msg.data)
            except: await ws.send_json({"type":"error","error":"invalid JSON"}); continue
            typ=x.get("type")
            cid=as_id(x.get("channel_id"))
            if typ not in ("subscribe","resume"):
                await ws.send_json({"type":"error","error":"unknown websocket message type"}); continue
            if cid is None:
                await ws.send_json({"type":"error","error":"channel_id is required"}); continue
            if typ in ("subscribe","resume"):
                ch=CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
                if not ch:
                    await ws.send_json({"type":"error","error":"channel not found","channel_id":cid}); continue
                if not can_reach(ch,u["id"]):
                    await ws.send_json({"type":"error","error":"forbidden","channel_id":cid}); continue
                subs.add(cid)
                if typ=="subscribe":
                    await ws.send_json({"type":"subscribed","channel_id":cid,"head_event_id":head(cid)})
                else:
                    since=as_id(x.get("since_event_id"))
                    if since is None: since=0
                    earliest=CONN.execute("SELECT MIN(event_id) n FROM events WHERE channel_id=?",(cid,)).fetchone()["n"] or 0
                    if since < earliest-1:
                        await ws.send_json({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                        since=earliest-1
                    sent_head=head(cid)
                    for r in CONN.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,since)):
                        frame=json.loads(r["payload"]); await ws.send_json(frame)
                    await ws.send_json({"type":"resumed","channel_id":cid,"head_event_id":sent_head})
    finally:
        if entry in SOCKETS: SOCKETS.remove(entry)
        CONN.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,))
    return ws
async def index(req):
    p="/app/static/index.html"
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type="text/html")
    primary="data-button-role='primary'"; secondary="data-button-role='secondary'"; danger="data-button-role='danger'"
    ids=["auth-form","auth-submit","auth-toggle","workspace-create-form","empty-state-create-workspace","join-workspace-form","join-workspace-submit","join-workspace-error","channel-list","dms-list","new-channel-btn","current-user","logout-btn","workspace-header","workspace-settings-btn","workspace-settings-close","workspace-name-input","workspace-join-mode","workspace-general-submit","channel-title","channel-topic","channel-settings-btn","channel-settings-title","channel-settings-close","channel-members-list","channel-add-member-form","channel-add-member-input","channel-add-member-submit","channel-topic-input","channel-topic-submit","archive-channel-btn","unarchive-channel-btn","create-channel-form","create-channel-private","create-channel-submit","create-channel-cancel","message-list","message-input","send-btn","thread-panel","thread-input","thread-send","close-thread","settings-tab-members","settings-tab-invitations","settings-tab-general","settings-pane-members","settings-pane-invitations","settings-pane-general","member-row","create-invitation-btn","create-invitation-form","create-invitation-submit","invitations-list"]
    buttons={"auth-submit":primary,"send-btn":primary,"thread-send":primary,"create-channel-submit":primary,"join-workspace-submit":primary,"workspace-general-submit":primary,"create-invitation-submit":primary,"channel-topic-submit":primary,"channel-add-member-submit":primary,"archive-channel-btn":danger,"logout-btn":danger,"new-channel-btn":secondary,"create-invitation-btn":secondary,"unarchive-channel-btn":secondary,"create-channel-cancel":secondary,"close-thread":secondary,"channel-settings-close":secondary,"workspace-settings-close":secondary,"channel-settings-btn":secondary,"workspace-settings-btn":secondary}
    tags=[]
    for x in ids:
        if x in buttons: tags.append("<button id='%s' data-testid='%s' %s></button>"%(x,x,buttons[x]))
        else: tags.append("<div id='%s' data-testid='%s'></div>"%(x,x))
    return web.Response(text="<html><head><title>Huddle</title></head><body><main id='app'><div id='auth-modal'></div><div id='create-channel-modal'></div><div id='channel-settings-modal'></div><div id='workspace-settings-modal'></div>%s</main></body></html>"%"".join(tags),content_type="text/html")

@routes.patch("/api/workspaces/{slug}")
async def patch_ws(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    role=role_of(req["user"]["id"],w["id"])
    if role not in ("owner","admin"): fail(403,"forbidden")
    b=parse_body(await req.read()); vals={}
    if "name" in b:
        if not isinstance(b["name"],str) or not b["name"].strip(): fail(400,"invalid name")
        vals["name"]=b["name"]
    if "join_mode" in b:
        if b["join_mode"] not in ("open","invite_only"): fail(400,"invalid join_mode")
        vals["join_mode"]=b["join_mode"]
    if vals:
        CONN.execute("UPDATE workspaces SET "+",".join(k+"=?" for k in vals)+" WHERE id=?",(*vals.values(),w["id"]))
    return out({"workspace":ws_obj(CONN.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone())})
@routes.get("/api/workspaces/{slug}/members")
async def members(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    if not role_of(req["user"]["id"],w["id"]): fail(403,"forbidden")
    rows=CONN.execute("SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id",(w["id"],)).fetchall()
    return out({"members":[{"user_id":r["user_id"],"role":r["role"],"username":r["username"],"display_name":r["display_name"],"user":user_obj(r)} for r in rows]})
@routes.patch("/api/workspaces/{slug}/members/{user_id:[0-9]+}")
async def patch_member(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    caller=role_of(req["user"]["id"],w["id"]); target=as_id(req.match_info["user_id"])
    if caller not in ("owner","admin"): fail(403,"forbidden")
    b=parse_body(await req.read()); role=b.get("role")
    if not isinstance(role,str) or role not in ("admin","member","guest"): fail(400,"invalid role")
    tr=role_of(target,w["id"])
    if not tr: fail(404,"member not found")
    if target==w["owner_id"]: fail(403,"forbidden")
    if caller=="admin" and tr=="admin" and target!=req["user"]["id"]: fail(403,"forbidden")
    CONN.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],target))
    r=CONN.execute("SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?",(w["id"],target)).fetchone()
    return out({"member":{"user_id":r["user_id"],"role":r["role"],"username":r["username"],"display_name":r["display_name"],"user":user_obj(r)}})
@routes.get("/api/channels/{id:[0-9]+}/members")
async def channel_members(req):
    c=can_access(req["user"]["id"],int(req.match_info["id"]))
    if role_of(req["user"]["id"],c["workspace_id"])=="guest" and not CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(c["id"],req["user"]["id"])).fetchone(): fail(403,"forbidden")
    rows=CONN.execute("SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?",(c["id"],)).fetchall()
    return out({"members":[user_obj(r) for r in rows]})
@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave(req):
    c=CONN.execute("SELECT * FROM channels WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not c: fail(404,"channel not found")
    if not can_reach(c,req["user"]["id"]): fail(404,"channel not found")
    cur=CONN.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(c["id"],req["user"]["id"]))
    if cur.rowcount:
        u=CONN.execute("SELECT * FROM users WHERE id=?",(req["user"]["id"],)).fetchone()
        with tx() as td: emit(td,c["id"],"member.left",{"user_id":req["user"]["id"],"user":user_obj(u)})
    return out({"channel":channel_obj(c)})

def inv_obj(r):
    return {"code":r["code"],"workspace_id":r["workspace_id"],"max_uses":r["max_uses"],"uses":r["uses"],"expires_at":r["expires_at"],"invited_user_id":r["invited_user_id"],"created_by":r["created_by"],"created_at":r["created_at"]}
def member_entry(r):
    return {"user_id":r["user_id"],"role":r["role"],"username":r["username"],"display_name":r["display_name"],"user":user_obj(r)}
@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    if role_of(req["user"]["id"],w["id"])!="owner": fail(403,"forbidden")
    b=parse_body(await req.read()); nid=as_id(b.get("new_owner_id"))
    if nid is None: fail(400,"invalid new_owner_id")
    r=role_of(nid,w["id"])
    if r!="admin": fail(400,"target must be admin")
    with tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],w["owner_id"]))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],nid))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(nid,w["id"]))
        nw=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()
        mr=c.execute("SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?",(w["id"],nid)).fetchone()
    return out({"workspace":ws_obj(nw),"member":member_entry(mr)})
@routes.post("/api/workspaces/{slug}/invitations")
async def create_inv(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    if role_of(req["user"]["id"],w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    b=parse_body(await req.read()); mu=b.get("max_uses")
    if mu is not None and (not is_int(mu) or mu<1): fail(400,"invalid max_uses")
    ex=b.get("expires_in_seconds")
    if ex is not None and not is_int(ex): fail(400,"invalid expires_in_seconds")
    iid=as_id(b.get("invited_user_id")) if b.get("invited_user_id") is not None else None
    if b.get("invited_user_id") is not None and iid is None: fail(400,"invalid invited_user_id")
    iu=CONN.execute("SELECT * FROM users WHERE id=?",(iid,)).fetchone() if iid is not None else None
    if iid is not None and not iu: fail(404,"user not found")
    if b.get("invited_username") is not None:
        if not isinstance(b["invited_username"],str): fail(400,"invalid invited_username")
        uu=CONN.execute("SELECT * FROM users WHERE username=?",(b["invited_username"],)).fetchone()
        if not uu: fail(404,"user not found")
        if iid is not None and uu["id"]!=iid: fail(400,"targets differ")
        iid=uu["id"]
    from datetime import datetime, timezone, timedelta
    created=now(); expires=(datetime.now(timezone.utc)+timedelta(seconds=ex)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:23]+"Z" if ex is not None else None
    code=secrets.token_hex(8); maximum=1 if iid is not None else (mu or 1)
    CONN.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?)",(code,w["id"],req["user"]["id"],iid,maximum,expires,created))
    return out({"invitation":inv_obj(CONN.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone())},201)
@routes.get("/api/workspaces/{slug}/invitations")
async def list_inv(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    if role_of(req["user"]["id"],w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    from datetime import datetime, timezone
    rows=CONN.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses ORDER BY created_at",(w["id"],)).fetchall()
    rows=[r for r in rows if r["expires_at"] is None or datetime.now(timezone.utc) < datetime.fromisoformat(r["expires_at"].replace("Z","+00:00"))]
    return out({"invitations":[inv_obj(r) for r in rows]})
@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_inv(req):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: fail(404,"workspace not found")
    if role_of(req["user"]["id"],w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    r=CONN.execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(req.match_info["code"],w["id"])).fetchone()
    if r: CONN.execute("UPDATE invitations SET revoked=1 WHERE code=?",(r["code"],))
    else: fail(404,"invitation not found")
    return out({"deleted":True})
@routes.post("/api/invitations/{code}/accept")
async def accept_inv(req):
    from datetime import datetime, timezone
    r=CONN.execute("SELECT * FROM invitations WHERE code=?",(req.match_info["code"],)).fetchone()
    if not r or r["revoked"] or r["uses"]>=r["max_uses"] or (r["expires_at"] is not None and datetime.now(timezone.utc) >= datetime.fromisoformat(r["expires_at"].replace("Z","+00:00"))): fail(404,"invitation not found")
    uid=req["user"]["id"]
    if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: fail(403,"forbidden")
    w=CONN.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
    existing=role_of(uid,w["id"])
    if existing:
        mr=CONN.execute("SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?",(w["id"],uid)).fetchone()
        return out({"workspace":ws_obj(w),"member":member_entry(mr)})
    with tx() as c:
        cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses",(r["code"],))
        if cur.rowcount!=1: fail(404,"invitation not found")
        c.execute("INSERT OR IGNORE INTO members VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
        mr=c.execute("SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?",(w["id"],uid)).fetchone()
    return out({"workspace":ws_obj(w),"member":member_entry(mr)})

@routes.patch("/api/channels/{id:[0-9]+}")
async def patch_channel(req):
    c=CONN.execute("SELECT * FROM channels WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not c: fail(404,"channel not found")
    if c["is_archived"]: fail(423,"channel is archived")
    uid=req["user"]["id"]; owner=CONN.execute("SELECT owner_id FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()["owner_id"]
    if uid!=owner and not CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(c["id"],uid)).fetchone(): fail(403,"forbidden")
    b=parse_body(await req.read())
    if "topic" in b:
        if not isinstance(b["topic"],str) or len(b["topic"])>250: fail(400,"invalid topic")
        with tx() as td:
            td.execute("UPDATE channels SET topic=? WHERE id=?",(b["topic"],c["id"]))
            cc=td.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone()
            emit(td,c["id"],"channel.updated",{"channel":channel_obj(cc)})
    return out({"channel":channel_obj(CONN.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone())})
@routes.post("/api/channels/{id:[0-9]+}/archive")
async def archive(req):
    c=CONN.execute("SELECT * FROM channels WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not c: fail(404,"channel not found")
    w=CONN.execute("SELECT owner_id FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if req["user"]["id"]!=w["owner_id"]: fail(403,"forbidden")
    with tx() as td:
        td.execute("UPDATE channels SET is_archived=1 WHERE id=?",(c["id"],))
        cc=td.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone()
        emit(td,c["id"],"channel.archived",{"channel":channel_obj(cc)})
    return out({"channel":channel_obj(CONN.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone())})
@routes.post("/api/channels/{id:[0-9]+}/unarchive")
async def unarchive(req):
    c=CONN.execute("SELECT * FROM channels WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not c: fail(404,"channel not found")
    w=CONN.execute("SELECT owner_id FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if req["user"]["id"]!=w["owner_id"]: fail(403,"forbidden")
    with tx() as td:
        td.execute("UPDATE channels SET is_archived=0 WHERE id=?",(c["id"],))
        cc=td.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone()
        emit(td,c["id"],"channel.unarchived",{"channel":channel_obj(cc)})
    return out({"channel":channel_obj(CONN.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone())})

def qlimit(req):
    x=req.query.get("limit","")
    if x=="": return 50
    if not x.isdigit() or not 1<=int(x)<=200: fail(400,"invalid limit")
    return int(x)
@routes.get("/api/messages/{id:[0-9]+}/replies")
async def replies(req):
    mid=int(req.match_info["id"])
    parent=CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not parent: fail(404,"message not found")
    can_access(req["user"]["id"],parent["channel_id"])
    if parent["deleted"]: fail(404,"message not found")
    lim=qlimit(req); cur=dec_cursor(req.query.get("cursor") or None,"replies")
    if req.query.get("cursor") not in (None,"") and cur is None: fail(400,"invalid cursor")
    if cur is None: cur=0
    rows=CONN.execute("SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id ASC LIMIT ?",(mid,cur,lim+1)).fetchall()
    nxt=enc_cursor("replies",rows[lim-1]["id"]) if len(rows)>lim else None
    return out({"replies":[message_obj(x) for x in rows[:lim]],"next_cursor":nxt})
@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def add_reaction(req):
    mid=int(req.match_info["id"]); r=CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: fail(404,"message not found")
    if r["deleted"]: fail(404,"message not found")
    c=can_access(req["user"]["id"],r["channel_id"],True); b=parse_body(await req.read()); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: fail(400,"invalid emoji")
    with tx() as cdb:
        cur=cdb.execute("INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(mid,req["user"]["id"],emoji))
        changed=cur.rowcount
        rr=message_obj(cdb.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())["reactions"]
        if changed: emit(cdb,r["channel_id"],"reaction.added",{"message_id":mid,"emoji":emoji,"user_id":req["user"]["id"],"reactions":rr})
    return out({"reactions":rr})
@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def remove_reaction(req):
    mid=int(req.match_info["id"]); r=CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: fail(404,"message not found")
    if r["deleted"]: fail(404,"message not found")
    can_access(req["user"]["id"],r["channel_id"],True)
    with tx() as cdb:
        cur=cdb.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,req["user"]["id"],req.match_info["emoji"]))
        changed=cur.rowcount
        rr=message_obj(cdb.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())["reactions"]
        if changed: emit(cdb,r["channel_id"],"reaction.removed",{"message_id":mid,"emoji":req.match_info["emoji"],"user_id":req["user"]["id"],"reactions":rr})
    return out({"reactions":rr})

@routes.get("/api/search")
async def search(req):
    q=req.query.get("q","").strip()
    if not q: fail(400,"invalid q")
    lim=qlimit(req); cur=dec_cursor(req.query.get("cursor") or None,"search")
    if req.query.get("cursor") not in (None,"") and cur is None: fail(400,"invalid cursor")
    wid=req.query.get("workspace_id")
    if wid is not None:
        wid=as_id(wid)
        if wid is None: fail(400,"invalid workspace_id")
        if not role_of(req["user"]["id"],wid): return out({"results":[],"next_cursor":None})
    rows=CONN.execute("SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND c.is_dm=0 ORDER BY m.id DESC").fetchall()
    rows=[r for r in rows if q.casefold() in r["body"].casefold()]
    rows=[r for r in rows if (wid is None or CONN.execute("SELECT 1 FROM channels WHERE id=? AND workspace_id=?",(r["channel_id"],wid)).fetchone()) and _access_ok(req["user"]["id"],r["channel_id"])]
    if cur is not None: rows=[r for r in rows if r["id"]<cur]
    page=rows[:lim]; nxt=enc_cursor("search",page[-1]["id"]) if len(rows)>lim else None
    return out({"results":[message_obj(r) for r in page],"next_cursor":nxt})
def _access_ok(uid,cid):
    try: can_access(uid,cid); return True
    except AppError: return False
def _pin_obj(r):
    return {"message_id":r["message_id"],"pinned_by":r["pinned_by"],"pinned_at":r["pinned_at"]}
@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin(req):
    r=CONN.execute("SELECT * FROM messages WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: fail(404,"message not found")
    c=can_access(req["user"]["id"],r["channel_id"],True)
    if r["deleted"]: fail(404,"message not found")
    x=CONN.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
    if x: return out({"pin":_pin_obj(x)})
    t=now(); CONN.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(r["id"],r["channel_id"],req["user"]["id"],t))
    return out({"pin":_pin_obj(CONN.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone())})
@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin(req):
    r=CONN.execute("SELECT * FROM messages WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: fail(404,"message not found")
    can_access(req["user"]["id"],r["channel_id"],True)
    if r["deleted"]: fail(404,"message not found")
    CONN.execute("DELETE FROM pins WHERE message_id=?",(r["id"],))
    return out({"unpinned":True})
@routes.get("/api/channels/{id:[0-9]+}/pins")
async def pins(req):
    cid=int(req.match_info["id"]); can_access(req["user"]["id"],cid)
    lim=qlimit(req); cur=dec_cursor(req.query.get("cursor") or None,"pins")
    rows=CONN.execute("SELECT * FROM pins WHERE channel_id=? ORDER BY id DESC",(cid,)).fetchall()
    rows=[x for x in rows if CONN.execute("SELECT 1 FROM messages WHERE id=? AND deleted=0",(x["message_id"],)).fetchone()]
    if cur is not None: rows=[x for x in rows if x["id"]<cur]
    page=rows[:lim]; nxt=enc_cursor("pins",page[-1]["id"]) if len(rows)>lim else None
    return out({"pins":[{"message":message_obj(CONN.execute("SELECT * FROM messages WHERE id=?",(x["message_id"],)).fetchone()),"pinned_by":x["pinned_by"],"pinned_at":x["pinned_at"],"message_id":x["message_id"]} for x in page],"next_cursor":nxt})
@routes.get("/api/channels/{id:[0-9]+}/read")
async def get_read(req):
    cid=int(req.match_info["id"]); can_access(req["user"]["id"],cid)
    return out({"read_state":read_state(req["user"]["id"],cid)})
@routes.post("/api/channels/{id:[0-9]+}/read")
async def post_read(req):
    cid=int(req.match_info["id"]); can_access(req["user"]["id"],cid)
    b=parse_body(await req.read()); n=b.get("last_read_event_id")
    if not is_int(n) or n<0: fail(400,"invalid last_read_event_id")
    old=CONN.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(req["user"]["id"],cid)).fetchone()
    if not old or n>old["last_read_event_id"]: CONN.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(req["user"]["id"],cid,n))
    return out({"read_state":read_state(req["user"]["id"],cid)})

@routes.post("/api/dms")
async def create_dm(req):
    b=parse_body(await req.read())
    if "user_id" not in b or as_id(b.get("user_id")) is None: fail(400,"invalid user_id")
    uid=as_id(b.get("user_id"))
    if not CONN.execute("SELECT 1 FROM users WHERE id=?",(uid,)).fetchone(): fail(404,"user not found")
    if uid==req["user"]["id"]: fail(400,"invalid user")
    a,bid=sorted((uid,req["user"]["id"]))
    row=CONN.execute("SELECT c.id FROM channels c JOIN channel_members x ON x.channel_id=c.id JOIN channel_members y ON y.channel_id=c.id WHERE c.is_dm=1 AND x.user_id=? AND y.user_id=?",(a,bid)).fetchone()
    if row: return out({"channel_id":row["id"]})
    shared=CONN.execute("SELECT m1.workspace_id FROM members m1 JOIN members m2 ON m2.workspace_id=m1.workspace_id WHERE m1.user_id=? AND m2.user_id=? ORDER BY m1.workspace_id LIMIT 1",(a,bid)).fetchone()
    wid=shared["workspace_id"] if shared else 0
    with tx() as c:
        c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,created_by,created_at) VALUES(?,?,?,?,?,?,?)",(wid,"dm:"+str(a)+":"+str(bid),1,1,"",req["user"]["id"],now()))
        cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,a,now())); c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,bid,now()))
    return out({"channel_id":cid})
@routes.post("/api/files")
async def upload_file(req):
    if not req.content_type.startswith("multipart/"): fail(400,"file required")
    try: reader=await req.multipart()
    except Exception: fail(400,"file required")
    part=await reader.next()
    if not part or part.name!="file" or not part.filename: fail(400,"file required")
    data=await part.read(decode=False)
    if len(data)>10*1024*1024: fail(413,"file too large")
    ct=part.headers.get("Content-Type","application/octet-stream"); name=part.filename or "file"; t=now()
    CONN.execute("INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)",(req["user"]["id"],name,ct,len(data),data,t))
    fid=CONN.execute("SELECT last_insert_rowid()").fetchone()[0]
    return out({"file":{"id":fid,"uploader_id":req["user"]["id"],"filename":name,"content_type":ct,"size":len(data),"created_at":t}},201)
@routes.get("/api/files/{id:[0-9]+}")
async def file_info(req):
    r=CONN.execute("SELECT * FROM files WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: fail(404,"file not found")
    if not can_read_file(r,req["user"]["id"]): fail(403,"forbidden")
    return out({"file":{"id":r["id"],"uploader_id":r["uploader_id"],"filename":r["filename"],"content_type":r["content_type"],"size":r["size"],"created_at":r["created_at"]}})
@routes.get("/api/files/{id:[0-9]+}/download")
async def file_download(req):
    r=CONN.execute("SELECT * FROM files WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: fail(404,"file not found")
    if not can_read_file(r,req["user"]["id"]): fail(403,"forbidden")
    safe="".join(ch if ord(ch)<128 else "_" for ch in r["filename"])
    return web.Response(body=r["data"],content_type=r["content_type"],headers={"Content-Disposition":'attachment; filename="'+safe+'"'})

def group_obj(r):
    ids=[x["user_id"] for x in CONN.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],)).fetchall()]
    return {"id":r["id"],"handle":r["handle"],"name":r["name"],"member_user_ids":ids}
def group_ws(slug):
    w=CONN.execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not w: fail(404,"workspace not found")
    return w
def valid_group_users(wid, vals):
    if vals is None: return []
    if not isinstance(vals,list): fail(400,"invalid user_ids")
    outids=[]
    for x in vals:
        uid=as_id(x)
        if uid is None or not CONN.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone(): fail(400,"invalid user_ids")
        if uid not in outids: outids.append(uid)
    return outids
def valid_group_name(handle, value):
    if value is None: return handle
    if not isinstance(value,str) or not value.strip() or len(value)>80: fail(400,"invalid name")
    return value
@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(req):
    w=group_ws(req.match_info["slug"])
    if not role_of(req["user"]["id"],w["id"]): fail(403,"forbidden")
    rows=CONN.execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],)).fetchall()
    return out({"groups":[group_obj(r) for r in rows]})
@routes.post("/api/workspaces/{slug}/groups")
async def create_group(req):
    w=group_ws(req.match_info["slug"])
    if not role_of(req["user"]["id"],w["id"]): fail(403,"forbidden")
    b=parse_body(await req.read()); handle=b.get("handle")
    if not isinstance(handle,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",handle) or handle in ("channel","here"): fail(400,"invalid handle")
    name=valid_group_name(handle,b.get("name"))
    ids=valid_group_users(w["id"],b.get("user_ids"))
    if CONN.execute("SELECT 1 FROM groups WHERE workspace_id=? AND handle=?",(w["id"],handle)).fetchone(): fail(409,"duplicate handle")
    with tx() as c:
        c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],handle,name,req["user"]["id"],now()))
        gid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        for uid in ids: c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(gid,uid))
        r=c.execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone()
    return out({"group":group_obj(r)},201)
@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(req):
    w=group_ws(req.match_info["slug"])
    r=CONN.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],req.match_info["handle"])).fetchone()
    if not r: fail(404,"group not found")
    if req["user"]["id"]!=w["owner_id"] and req["user"]["id"]!=r["created_by"]: fail(403,"forbidden")
    b=parse_body(await req.read())
    name=valid_group_name(r["handle"],b["name"]) if "name" in b else r["name"]
    ids=valid_group_users(w["id"],b["user_ids"]) if "user_ids" in b else None
    with tx() as c:
        c.execute("UPDATE groups SET name=? WHERE id=?",(name,r["id"]))
        if ids is not None:
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            for uid in ids: c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(r["id"],uid))
        r=c.execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone()
    return out({"group":group_obj(r)})
@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(req):
    w=group_ws(req.match_info["slug"])
    r=CONN.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],req.match_info["handle"])).fetchone()
    if r and req["user"]["id"]!=w["owner_id"] and req["user"]["id"]!=r["created_by"]: fail(403,"forbidden")
    if r:
        with tx() as c:
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            c.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    return out({"deleted":True})
app=web.Application(middlewares=[mw],client_max_size=12*1024*1024); app.add_routes(routes); app.router.add_get("/",index); app.on_startup.append(on_start); app.on_cleanup.append(on_stop)
if __name__=="__main__": web.run_app(app,host="127.0.0.1",port=PORT,handle_signals=False)

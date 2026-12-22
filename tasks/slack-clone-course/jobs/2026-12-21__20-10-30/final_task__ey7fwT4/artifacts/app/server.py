import os, json, re, secrets, asyncio, traceback, hashlib
from aiohttp import web, WSMsgType
import core
import notify
NODE=int(os.environ.get("NODE_ID","0")); PORT=int(os.environ.get("PORT","8000"))
routes=web.RouteTableDef()
SOCKETS=set()
def out(data,status=200): return web.json_response(data,status=status)
def token_user(req):
    h=req.headers.get("Authorization","")
    if not h.lower().startswith("bearer "): core.fail(401,"unauthorized")
    tok=h[7:].strip()
    if not tok: core.fail(401,"unauthorized")
    r=core._CONN.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(tok,)).fetchone()
    if not r: core.fail(401,"unauthorized")
    return r
@web.middleware
async def mw(req,handler):
    try:
        if req.path.startswith("/api/") and req.path not in ("/api/health","/api/auth/register","/api/auth/login"):
            if req.path=="/api/ws": pass
            else: req["user"]=token_user(req)
        return await handler(req)
    except core.Failure as e: return out({"error":e.msg},e.status)
    except web.HTTPException as e: return out({"error":e.reason},e.status)
    except Exception as e:
        traceback.print_exc()
        return out({"error":"internal: "+repr(e)},500)
@routes.get("/api/health")
async def health(req): return out({"status":"ok","node_id":NODE})
@routes.post("/api/auth/register")
async def register(req):
    b=core.parse_body(await req.read()); u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",u) or not isinstance(p,str) or len(p)<8: core.fail(400,"invalid registration")
    salt=secrets.token_bytes(16); ph=core.password_hash(p,salt); name=b.get("display_name",u)
    if not isinstance(name,str): core.fail(400,"invalid display_name")
    try:
        with core.tx() as c:
            cur=c.execute("INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)",(u,name,salt,ph))
            uid=cur.lastrowid; tok=secrets.token_urlsafe(32); c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(tok,uid))
        r=core._CONN.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
        return out({"user":core.user_obj(r),"token":tok},201)
    except Exception as e:
        if "UNIQUE" in str(e): core.fail(409,"username already exists")
        raise
@routes.post("/api/auth/login")
async def login(req):
    b=core.parse_body(await req.read()); u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not isinstance(p,str): core.fail(400,"invalid login")
    r=core._CONN.execute("SELECT * FROM users WHERE username=?",(u,)).fetchone()
    if not r or not isinstance(p,str) or not hashlib.pbkdf2_hmac("sha256",p.encode(),r["password_salt"],150000)==r["password_hash"]: core.fail(401,"invalid credentials")
    tok=secrets.token_urlsafe(32); core._CONN.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(tok,r["id"],))
    return out({"user":core.user_obj(r),"token":tok})
@routes.get("/api/auth/me")
async def me(req): return out({"user":core.user_obj(req["user"])})
@routes.get("/api/users/{id:[0-9]+}")
async def get_user(req):
    r=core._CONN.execute("SELECT * FROM users WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: core.fail(404,"unknown user")
    return out({"user":core.user_obj(r)})
@routes.patch("/api/users/me")
async def patch_me(req):
    b=core.parse_body(await req.read()); allowed={"display_name","timezone","avatar_url","status_text","status_emoji"}
    vals={k:v for k,v in b.items() if k in allowed}
    if any(not isinstance(v,str) for v in vals.values()): core.fail(400,"invalid profile")
    limits={"display_name":80,"status_text":100,"status_emoji":64,"avatar_url":500,"timezone":64}
    if any(len(v)>limits[k] for k,v in vals.items()): core.fail(400,"invalid profile")
    if "display_name" in vals and (not vals["display_name"].strip()): core.fail(400,"invalid display_name")
    if "timezone" in vals:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(vals["timezone"])
        except Exception: core.fail(400,"invalid timezone")
    with core.tx() as c:
        for k,v in vals.items(): c.execute("UPDATE users SET %s=? WHERE id=?"%k,(v,req["user"]["id"]))
        u=c.execute("SELECT * FROM users WHERE id=?",(req["user"]["id"],)).fetchone()
        core.emit_global(c,{"type":"user.updated","user":core.user_obj(u)})
    r=core._CONN.execute("SELECT * FROM users WHERE id=?",(req["user"]["id"],)).fetchone()
    return out({"user":core.user_obj(r)})
@routes.post("/api/workspaces")
async def create_ws(req):
    b=core.parse_body(await req.read()); slug=b.get("slug"); name=b.get("name"); jm=b.get("join_mode") or "open"
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug) or not isinstance(name,str) or not name.strip() or jm not in ("open","invite_only"): core.fail(400,"invalid workspace")
    uid=req["user"]["id"]
    try:
        with core.tx() as c:
            cur=c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,jm,core.now()))
            wid=cur.lastrowid; c.execute("INSERT INTO members VALUES(?,?,?,?)",(wid,uid,"owner",core.now()))
            cur=c.execute("INSERT INTO channels(workspace_id,name,created_by,created_at) VALUES(?,?,?,?)",(wid,"general",uid,core.now()))
            cid=cur.lastrowid; c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,uid,core.now()))
        return out({"workspace":core.ws_obj(core._CONN.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()),"general_channel":core.channel_obj(core._CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone())},201)
    except Exception as e:
        if "UNIQUE" in str(e): core.fail(409,"duplicate workspace")
        raise
@routes.get("/api/workspaces")
async def list_ws(req):
    rows=core._CONN.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?",(req["user"]["id"],)).fetchall()
    return out({"workspaces":[core.ws_obj(r) for r in rows]})
@routes.get("/api/workspaces/{slug}")
async def detail_ws(req):
    w=core.get_ws(req.match_info["slug"]); uid=req["user"]["id"]; role=core.role_of(uid,w["id"])
    if not role and w["join_mode"]=="invite_only": core.fail(403,"forbidden")
    incp=req.query.get("include_private","").lower() in ("1","true") and role in ("owner","admin")
    inca=req.query.get("include_archived","").lower() in ("1","true")
    rows=core._CONN.execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(w["id"],)).fetchall()
    rows=[x for x in rows if (inca or not x["is_archived"]) and (not x["is_private"] or core.is_ch_member(uid,x["id"]) or incp)]
    return out({"workspace":core.ws_obj(w),"channels":[core.channel_obj(x) for x in rows],"read_state":[core.read_state(uid,x["id"]) for x in rows]})
@routes.patch("/api/workspaces/{slug}")
async def patch_ws(req):
    w=core.get_ws(req.match_info["slug"]); role=core.role_of(req["user"]["id"],w["id"])
    if role not in ("owner","admin"): core.fail(403,"forbidden")
    b=core.parse_body(await req.read())
    if "join_mode" in b and b["join_mode"] not in ("open","invite_only"): core.fail(400,"invalid join_mode")
    if "name" in b and (not isinstance(b["name"],str) or not b["name"].strip()): core.fail(400,"invalid name")
    with core.tx() as c:
        if "name" in b:c.execute("UPDATE workspaces SET name=? WHERE id=?",(b["name"],w["id"]))
        if "join_mode" in b:c.execute("UPDATE workspaces SET join_mode=? WHERE id=?",(b["join_mode"],w["id"]))
    return out({"workspace":core.ws_obj(core.get_ws(w["slug"]))})
@routes.patch("/api/workspaces/{slug}/members/{user_id:[0-9]+}")
async def patch_member(req):
    w=core.get_ws(req.match_info["slug"]); actor=core.role_of(req["user"]["id"],w["id"])
    if actor not in ("owner","admin"): core.fail(403,"forbidden")
    b=core.parse_body(await req.read()); role=b.get("role")
    if role not in ("admin","member","guest"): core.fail(400,"invalid role")
    uid=int(req.match_info["user_id"]); target=core._CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone()
    if not target: core.fail(404,"unknown member")
    if target["role"]=="owner" or (actor=="admin" and target["role"]=="admin" and uid!=req["user"]["id"]): core.fail(403,"forbidden")
    core._CONN.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],uid))
    return out({"member":core.member_obj(core._CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone())})
@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(req):
    w=core._CONN.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: core.fail(404,"unknown workspace")
    role=core.role_of(req["user"]["id"],w["id"])
    if not role or role=="guest": core.fail(403,"forbidden")
    b=core.parse_body(await req.read())
    if b.get("is_private") and role not in ("owner","admin"): core.fail(403,"forbidden")
    priv=b.get("is_private",False)
    if priv is None: priv=False
    if not isinstance(priv,bool): core.fail(400,"invalid privacy")
    topic=b.get("topic","")
    if topic is None: topic=""
    if not isinstance(topic,str) or len(topic)>250: core.fail(400,"invalid topic")
    priv=b.get("is_private",False)
    if priv is None: priv=False
    if not isinstance(priv,bool): core.fail(400,"invalid privacy")
    topic=b.get("topic","")
    if topic is None: topic=""
    if not isinstance(topic,str) or len(topic)>250: core.fail(400,"invalid topic")
    name=b.get("name")
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name): core.fail(400,"invalid channel")
    if priv and role not in ("owner","admin"): core.fail(403,"forbidden")
    try:
        with core.tx() as c:
            cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,topic,created_by,created_at) VALUES(?,?,?,?,?,?)",(w["id"],name,priv,topic,req["user"]["id"],core.now()))
            cid=cur.lastrowid; c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,req["user"]["id"],core.now()))
        return out({"channel":core.channel_obj(core._CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone())},201)
    except Exception as e:
        if "UNIQUE" in str(e): core.fail(409,"duplicate channel")
        raise
@routes.post("/api/channels/{id:[0-9]+}/join")
async def join(req):
    c=core._CONN.execute("SELECT * FROM channels WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not c: core.fail(404,"unknown channel")
    if c["is_archived"]: core.fail(423,"archived")
    uid=req["user"]["id"]
    role=core.role_of(uid,c["workspace_id"])
    if c["is_private"]:
        if core.is_ch_member(uid,c["id"]): return out({"channel":core.channel_obj(c)})
        core.fail(403,"private channel")
    if role=="guest": core.fail(403,"guest cannot join")
    if core.is_ch_member(uid,c["id"]): return out({"channel":core.channel_obj(c)})
    w=core._CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if not role:
        if w["join_mode"]!="open": core.fail(403,"invite required")
        with core.tx() as db:
            db.execute("INSERT INTO members VALUES(?,?,?,?)",(c["workspace_id"],uid,"member",core.now()))
            db.execute("INSERT INTO channel_members VALUES(?,?,?)",(c["id"],uid,core.now()))
            u=db.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            core.emit(db,c["id"],"member.joined",{"user_id":uid,"user":core.user_obj(u)})
    else:
        with core.tx() as db:
            db.execute("INSERT INTO channel_members VALUES(?,?,?)",(c["id"],uid,core.now()))
            u=db.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            core.emit(db,c["id"],"member.joined",{"user_id":uid,"user":core.user_obj(u)})
    return out({"channel":core.channel_obj(c)})
@routes.patch("/api/channels/{id:[0-9]+}")
async def patch_channel(req):
    c=core.get_channel(int(req.match_info["id"])); uid=req["user"]["id"]
    if c["is_archived"]: core.fail(423,"archived")
    w=core._CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if not core.is_ch_member(uid,c["id"]) and not (w["owner_id"]==uid): core.fail(403,"forbidden")
    b=core.parse_body(await req.read())
    if "topic" in b and (b["topic"] is None or not isinstance(b["topic"],str) or len(b["topic"])>250): core.fail(400,"invalid topic")
    if "topic" in b:
        with core.tx() as db:
            db.execute("UPDATE channels SET topic=? WHERE id=?",(b["topic"],c["id"]))
            core.emit(db,c["id"],"channel.updated",{"channel":core.channel_obj(db.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone())})
    return out({"channel":core.channel_obj(core.get_channel(c["id"]))})
@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave(req):
    c=core.get_channel(int(req.match_info["id"]))
    if not core.can_reach(c,req["user"]["id"]): core.fail(404,"unknown channel")
    with core.tx() as db:
        cur=db.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(c["id"],req["user"]["id"]))
        if cur.rowcount:
            u=db.execute("SELECT * FROM users WHERE id=?",(req["user"]["id"],)).fetchone()
            core.emit(db,c["id"],"member.left",{"user_id":req["user"]["id"],"user":core.user_obj(u)})
    return out({"channel":core.channel_obj(c)})
@routes.get("/api/channels/{id:[0-9]+}/members")
async def channel_members(req):
    c=core.get_channel(int(req.match_info["id"]))
    if not core.can_access(req["user"]["id"],c["id"]): core.fail(403,"forbidden")
    rows=core._CONN.execute("SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id",(c["id"],)).fetchall()
    return out({"members":[core.user_obj(x) for x in rows]})
async def set_archive(req,flag):
    c=core.get_channel(int(req.match_info["id"])); w=core._CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if w["owner_id"]!=req["user"]["id"]: core.fail(403,"forbidden")
    if bool(c["is_archived"]) != bool(flag):
        with core.tx() as db:
            db.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(flag),c["id"]))
            kind="channel.archived" if flag else "channel.unarchived"
            core.emit(db,c["id"],kind,{"channel":core.channel_obj(db.execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone())})
    return out({"channel":core.channel_obj(core.get_channel(c["id"]))})
@routes.post("/api/channels/{id:[0-9]+}/archive")
async def archive(req): return await set_archive(req,True)
@routes.post("/api/channels/{id:[0-9]+}/unarchive")
async def unarchive(req): return await set_archive(req,False)
def list_limit(req):
    v=req.query.get("limit","50")
    if v=="": v="50"
    if not isinstance(v,str) or not v.isdigit() or not 1<=int(v)<=200: core.fail(400,"invalid limit")
    return int(v)
def msg_access(mid):
    r=core._CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(mid,)).fetchone()
    if not r: core.fail(404,"unknown message")
    if not core.can_access(req_user,r["channel_id"]): core.fail(403,"forbidden")
    return r
@routes.get("/api/channels/{id:[0-9]+}/messages")
async def messages(req):
    cid=int(req.match_info["id"]); c=core.get_channel(cid)
    if not core.can_access(req["user"]["id"],cid): core.fail(403,"forbidden")
    lim=list_limit(req); last=core.dec_cursor(req.query.get("cursor"),"messages")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"
    args=[cid]
    if last is not None: q+=" AND id<?"; args.append(last)
    rows=core._CONN.execute(q+" ORDER BY id DESC LIMIT ?",args+[lim+1]).fetchall()
    more=len(rows)>lim; rows=rows[:lim]
    return out({"messages":[core.message_obj(x) for x in rows],"next_cursor":core.enc_cursor("messages",rows[-1]["id"]) if more else None})
def command_of(body):
    if not isinstance(body,str) or not body.startswith("/") or body.startswith("//"): return None,None
    rest=body[1:]
    if not rest or rest[0].isspace(): core.fail(400,"unknown command")
    parts=rest.split(None,1); cmd=parts[0] if parts else ""
    text=parts[1].strip() if len(parts)>1 else ""
    if cmd not in ("me","shrug","topic","invite","archive","unarchive"): core.fail(400,"unknown command")
    return cmd,text
@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post_message(req):
    cid=int(req.match_info["id"]); c=core.get_channel(cid); raw=await req.read(); b=core.parse_body(raw); body=b.get("body")
    cmd,text=command_of(body) if isinstance(body,str) else (None,None)
    uid=req["user"]["id"]
    if c["is_archived"] and cmd!="unarchive": core.fail(423,"archived")
    if not core.can_access(uid,cid): core.fail(403,"forbidden")
    if not isinstance(body,str) or not body.strip(): core.fail(400,"empty message")
    w=core._CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if cmd in ("topic","invite","archive","unarchive"):
        if cmd=="topic":
            if not core.is_ch_member(uid,cid) and w["owner_id"]!=uid: core.fail(403,"forbidden")
            if len(text)>250: core.fail(400,"invalid topic")
            with core.tx() as db:
                db.execute("UPDATE channels SET topic=? WHERE id=?",(text,cid))
                ch=db.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
                core.emit(db,cid,"channel.updated",{"channel":core.channel_obj(ch)})
            return out({"message":None,"channel":core.channel_obj(core.get_channel(cid))},201)
        if cmd in ("archive","unarchive"):
            if w["owner_id"]!=uid: core.fail(403,"forbidden")
            flag=cmd=="archive"
            if bool(c["is_archived"])!=flag:
                with core.tx() as db:
                    db.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(flag),cid))
                    ch=db.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
                    core.emit(db,cid,"channel.archived" if flag else "channel.unarchived",{"channel":core.channel_obj(ch)})
            return out({"message":None,"channel":core.channel_obj(core.get_channel(cid))},201)
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): core.fail(400,"invalid invite")
        target=core._CONN.execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
        if not target or not core.role_of(target["id"],c["workspace_id"]): core.fail(400,"invalid invite")
        inserted=False
        with core.tx() as db:
            cur=db.execute("INSERT OR IGNORE INTO channel_members VALUES(?,?,?)",(cid,target["id"],core.now()))
            inserted=cur.rowcount==1
            if inserted: core.emit(db,cid,"member.joined",{"user_id":target["id"],"user":core.user_obj(target)})
        return out({"message":None,"channel":core.channel_obj(core.get_channel(cid)),"invited_user":core.user_obj(target)},201)
    if cmd=="me" and not text: core.fail(400,"empty command")
    if cmd=="shrug": body=text+" ¯\\_(ツ)_/¯" if text else "¯\\_(ツ)_/¯"
    fids=b.get("file_ids")
    if fids is None: fids=[]
    if not isinstance(fids,list) or len({str(x) for x in fids}) != len(fids): core.fail(400,"invalid files")
    fids=[core.as_id(x) for x in fids]
    if any(x is None for x in fids): core.fail(400,"invalid files")
    for fid in fids:
        fr=core._CONN.execute("SELECT uploader_id,message_id FROM files WHERE id=?",(fid,)).fetchone()
        if not fr or fr["uploader_id"]!=uid or fr["message_id"] is not None: core.fail(400,"invalid files")
    parent=b.get("parent_id"); pid=None
    if parent is not None:
        pid=core.as_id(parent)
        if pid is None: core.fail(400,"invalid parent")
        pr=core._CONN.execute("SELECT * FROM messages WHERE id=?",(pid,)).fetchone()
        if not pr or pr["deleted"]: core.fail(404,"unknown parent")
        if pr["channel_id"]!=cid: core.fail(400,"parent channel mismatch")
    with core.tx() as db:
        cur=db.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)",(cid,uid,body,pid,core.now()))
        mid=cur.lastrowid
        for mention in core.resolve_mentions(db,body,uid,cid): db.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention))
        for pos,fid in enumerate(fids): db.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,fid))
        mr=db.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        eid,_=core.emit(db,cid,"message.reply" if pid else "message.created",{"message":core.message_obj(mr),**({"parent_id":pid} if pid else {})})
        db.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
    return out({"message":core.message_obj(core._CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())},201)
@routes.get("/api/messages/{id:[0-9]+}/replies")
async def replies(req):
    mid=int(req.match_info["id"]); parent=core._CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(mid,)).fetchone()
    if not parent: core.fail(404,"unknown message")
    if not core.can_access(req["user"]["id"],parent["channel_id"]): core.fail(403,"forbidden")
    lim=list_limit(req); last=core.dec_cursor(req.query.get("cursor"),"replies")
    q="SELECT * FROM messages WHERE parent_id=? AND deleted=0"; args=[mid]
    if last is not None:q+=" AND id>?"; args.append(last)
    rows=core._CONN.execute(q+" ORDER BY id ASC LIMIT ?",args+[lim+1]).fetchall()
    more=len(rows)>lim; rows=rows[:lim]
    return out({"replies":[core.message_obj(x) for x in rows],"next_cursor":core.enc_cursor("replies",rows[-1]["id"]) if more else None})
@routes.patch("/api/messages/{id:[0-9]+}")
async def edit_message(req):
    mid=int(req.match_info["id"]); m=core._CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not m: core.fail(404,"unknown message")
    if core._CONN.execute("SELECT is_archived FROM channels WHERE id=?",(m["channel_id"],)).fetchone()["is_archived"]: core.fail(423,"archived")
    if not core.can_access(req["user"]["id"],m["channel_id"]): core.fail(403,"forbidden")
    if m["author_id"]!=req["user"]["id"]: core.fail(403,"forbidden")
    if m["deleted"]: core.fail(409,"deleted")
    b=core.parse_body(await req.read()); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): core.fail(400,"empty message")
    with core.tx() as db:
        db.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,core.now(),mid))
        db.execute("DELETE FROM mentions WHERE message_id=?",(mid,))
        for mention in core.resolve_mentions(db,body,req["user"]["id"],m["channel_id"]):
            db.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention))
        mr=db.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone(); core.emit(db,m["channel_id"],"message.updated",{"message":core.message_obj(mr)})
    return out({"message":core.message_obj(core._CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())})
@routes.delete("/api/messages/{id:[0-9]+}")
async def delete_message(req):
    mid=int(req.match_info["id"]); m=core._CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not m: core.fail(404,"unknown message")
    ch=core.get_channel(m["channel_id"])
    if ch["is_archived"]: core.fail(423,"archived")
    if not core.can_access(req["user"]["id"],ch["id"]): core.fail(403,"forbidden")
    w=core._CONN.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if m["deleted"]: return out({"deleted":True})
    if m["author_id"]!=req["user"]["id"] and w["owner_id"]!=req["user"]["id"]: core.fail(403,"forbidden")
    with core.tx() as db:
        db.execute("UPDATE messages SET deleted=1 WHERE id=?",(mid,))
        core.scrub_events(db,m)
        core.emit(db,ch["id"],"message.deleted",{"message_id":mid,"parent_id":m["parent_id"],"message":{"id":mid,"channel_id":ch["id"],"parent_id":m["parent_id"]}})
    return out({"deleted":True})
def reactions_for(mid):
    outv=[]; seen=set()
    for x in core._CONN.execute("SELECT emoji FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)):
        if x["emoji"] in seen: continue
        seen.add(x["emoji"])
        us=[int(y["user_id"]) for y in core._CONN.execute("SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid",(mid,x["emoji"]))]
        outv.append({"emoji":x["emoji"],"count":len(us),"user_ids":us})
    return outv
@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def add_reaction(req):
    mid=int(req.match_info["id"]); m=core._CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(mid,)).fetchone()
    if not m: core.fail(404,"unknown message")
    ch=core.get_channel(m["channel_id"])
    if ch["is_archived"]: core.fail(423,"archived")
    if not core.can_access(req["user"]["id"],ch["id"]): core.fail(403,"forbidden")
    b=core.parse_body(await req.read()); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: core.fail(400,"invalid emoji")
    exists=core._CONN.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,req["user"]["id"],emoji)).fetchone()
    if not exists:
        with core.tx() as db:
            db.execute("INSERT INTO reactions VALUES(?,?,?)",(mid,req["user"]["id"],emoji))
            core.emit(db,ch["id"],"reaction.added",{"message_id":mid,"emoji":emoji,"user_id":req["user"]["id"],"reactions":reactions_for(mid)})
    return out({"reactions":reactions_for(mid)})
@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def remove_reaction(req):
    mid=int(req.match_info["id"]); m=core._CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(mid,)).fetchone()
    if not m: core.fail(404,"unknown message")
    ch=core.get_channel(m["channel_id"])
    if ch["is_archived"]: core.fail(423,"archived")
    if not core.can_access(req["user"]["id"],ch["id"]): core.fail(403,"forbidden")
    emoji=req.match_info["emoji"]; exists=core._CONN.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,req["user"]["id"],emoji)).fetchone()
    if exists:
        with core.tx() as db:
            db.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,req["user"]["id"],emoji))
            core.emit(db,ch["id"],"reaction.removed",{"message_id":mid,"emoji":emoji,"user_id":req["user"]["id"],"reactions":reactions_for(mid)})
    return out({"reactions":reactions_for(mid)})
@routes.get("/api/search")
async def search(req):
    q=req.query.get("q","").strip()
    if not q: core.fail(400,"query required")
    wid=req.query.get("workspace_id")
    if wid is not None:
        wid=core.as_id(wid)
        if wid is None: core.fail(400,"invalid workspace_id")
        if not core.role_of(req["user"]["id"],wid): return out({"results":[],"next_cursor":None})
    lim=list_limit(req); last=core.dec_cursor(req.query.get("cursor"),"search")
    rows=core._CONN.execute("SELECT * FROM messages WHERE deleted=0 AND lower(body) LIKE lower(?) ESCAPE '\\' ORDER BY id DESC",("%"+q.replace("%","\\%").replace("_","\\_")+"%",)).fetchall()
    rows=[r for r in rows if (wid is None or core._CONN.execute("SELECT workspace_id FROM channels WHERE id=?",(r["channel_id"],)).fetchone()["workspace_id"]==wid) and core.can_access(req["user"]["id"],r["channel_id"]) and (last is None or r["id"]<last)]
    more=len(rows)>lim; rows=rows[:lim]
    return out({"results":[core.message_obj(r) for r in rows],"next_cursor":core.enc_cursor("search",rows[-1]["id"]) if more else None})
@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin(req):
    mid=int(req.match_info["id"]); m=core._CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(mid,)).fetchone()
    if not m: core.fail(404,"unknown message")
    ch=core.get_channel(m["channel_id"])
    if ch["is_archived"]: core.fail(423,"archived")
    if not core.can_access(req["user"]["id"],ch["id"]): core.fail(403,"forbidden")
    r=core._CONN.execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    if not r:
        core._CONN.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(mid,ch["id"],req["user"]["id"],core.now()))
        r=core._CONN.execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    return out({"pin":{"message_id":int(r["message_id"]),"pinned_by":int(r["pinned_by"]),"pinned_at":r["pinned_at"]}})
@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin(req):
    mid=int(req.match_info["id"]); m=core._CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(mid,)).fetchone()
    if not m: core.fail(404,"unknown message")
    ch=core.get_channel(m["channel_id"])
    if ch["is_archived"]: core.fail(423,"archived")
    if not core.can_access(req["user"]["id"],ch["id"]): core.fail(403,"forbidden")
    core._CONN.execute("DELETE FROM pins WHERE message_id=?",(mid,))
    return out({"unpinned":True})
@routes.get("/api/channels/{id:[0-9]+}/pins")
async def pins(req):
    cid=int(req.match_info["id"]); core.get_channel(cid)
    if not core.can_access(req["user"]["id"],cid): core.fail(403,"forbidden")
    lim=list_limit(req); last=core.dec_cursor(req.query.get("cursor"),"pins")
    q="SELECT * FROM pins WHERE channel_id=?"; args=[cid]
    if last is not None:q+=" AND id<?"; args.append(last)
    rows=core._CONN.execute(q+" ORDER BY id DESC LIMIT ?",args+[lim+1]).fetchall()
    more=len(rows)>lim; rows=rows[:lim]; vals=[]
    for r in rows:
        m=core._CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(r["message_id"],)).fetchone()
        if m: vals.append({"message":core.message_obj(m),"pinned_by":int(r["pinned_by"]),"pinned_at":r["pinned_at"],"message_id":int(r["message_id"])})
    return out({"pins":vals,"next_cursor":core.enc_cursor("pins",rows[-1]["id"]) if more else None})
@routes.get("/api/channels/{id:[0-9]+}/read")
async def get_read(req):
    cid=int(req.match_info["id"]); core.get_channel(cid)
    if not core.can_access(req["user"]["id"],cid): core.fail(403,"forbidden")
    return out({"read_state":core.read_state(req["user"]["id"],cid)})
@routes.post("/api/channels/{id:[0-9]+}/read")
async def post_read(req):
    cid=int(req.match_info["id"]); core.get_channel(cid)
    if not core.can_access(req["user"]["id"],cid): core.fail(403,"forbidden")
    b=core.parse_body(await req.read()); n=b.get("last_read_event_id")
    if not core.is_int(n) or n<0: core.fail(400,"invalid read state")
    old=core.read_state(req["user"]["id"],cid)["last_read_event_id"]
    if n>old: core._CONN.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(req["user"]["id"],cid,n))
    return out({"read_state":core.read_state(req["user"]["id"],cid)})
def group_obj(r):
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],"member_user_ids":[int(x["user_id"]) for x in core._CONN.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY pos ASC,rowid ASC",(r["id"],))]}
def validate_group_body(b,wid,partial=False):
    name=b.get("name")
    if not partial or "name" in b:
        name=b.get("name")
        if name is None: name=b.get("handle","")
        if not isinstance(name,str) or not name.strip() or len(name)>80: core.fail(400,"invalid name")
    if "user_ids" in b and b["user_ids"] is not None:
        if not isinstance(b["user_ids"],list): core.fail(400,"invalid user_ids")
        ids=[core.as_id(x) for x in b["user_ids"]]
        if any(x is None for x in ids): core.fail(400,"invalid user_ids")
        ids=list(dict.fromkeys(ids))
        for uid in ids:
            if not core._CONN.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone(): core.fail(400,"invalid user_ids")
        return name,ids
    return name,None
@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(req):
    w=core.get_ws(req.match_info["slug"])
    if not core.role_of(req["user"]["id"],w["id"]): core.fail(403,"forbidden")
    return out({"groups":[group_obj(x) for x in core._CONN.execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],))]})
@routes.post("/api/workspaces/{slug}/groups")
async def create_group(req):
    w=core.get_ws(req.match_info["slug"])
    if not core.role_of(req["user"]["id"],w["id"]): core.fail(403,"forbidden")
    b=core.parse_body(await req.read()); h=b.get("handle")
    if not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here"): core.fail(400,"invalid handle")
    if "name" not in b or b.get("name") is None: b["name"]=h
    name,ids=validate_group_body(b,w["id"]); ids=[] if ids is None else ids
    try:
        with core.tx() as c:
            cur=c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],h,name,req["user"]["id"],core.now()))
            gid=cur.lastrowid
            for pos,uid in enumerate(ids):c.execute("INSERT INTO group_members(group_id,user_id,pos) VALUES(?,?,?)",(gid,uid,pos))
    except Exception as e:
        if "UNIQUE" in str(e): core.fail(409,"duplicate group")
        raise
    return out({"group":group_obj(core._CONN.execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone())},201)
@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(req):
    w=core.get_ws(req.match_info["slug"]); g=core._CONN.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],req.match_info["handle"])).fetchone()
    if not g: core.fail(404,"unknown group")
    if g["created_by"]!=req["user"]["id"] and w["owner_id"]!=req["user"]["id"]: core.fail(403,"forbidden")
    b=core.parse_body(await req.read())
    if "name" not in b or b.get("name") is None: b["name"]=g["name"]
    name,ids=validate_group_body(b,w["id"],True)
    with core.tx() as c:
        if "name" in b:c.execute("UPDATE groups SET name=? WHERE id=?",(name,g["id"]))
        if ids is not None:
            c.execute("DELETE FROM group_members WHERE group_id=?",(g["id"],))
            for pos,uid in enumerate(ids):c.execute("INSERT INTO group_members(group_id,user_id,pos) VALUES(?,?,?)",(g["id"],uid,pos))
    return out({"group":group_obj(core._CONN.execute("SELECT * FROM groups WHERE id=?",(g["id"],)).fetchone())})
@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(req):
    w=core.get_ws(req.match_info["slug"]); g=core._CONN.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],req.match_info["handle"])).fetchone()
    if not g:return out({"deleted":True})
    if g["created_by"]!=req["user"]["id"] and w["owner_id"]!=req["user"]["id"]: core.fail(403,"forbidden")
    with core.tx() as c:
        c.execute("DELETE FROM group_members WHERE group_id=?",(g["id"],)); c.execute("DELETE FROM groups WHERE id=?",(g["id"],))
    return out({"deleted":True})
@routes.post("/api/dms")
async def create_dm(req):
    b=core.parse_body(await req.read()); other=core.as_id(b.get("user_id")); uid=req["user"]["id"]
    if other is None or other==uid: core.fail(400,"invalid user_id")
    u=core._CONN.execute("SELECT id FROM users WHERE id=?",(other,)).fetchone()
    if not u: core.fail(404,"unknown user")
    low,high=sorted((uid,other)); name=f"dm:{low}:{high}"
    existing=core._CONN.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
    if existing: return out({"channel_id":int(existing["id"])})
    with core.tx() as c:
        existing=c.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
        if existing: cid=int(existing["id"])
        else:
            shared=c.execute("SELECT MIN(a.workspace_id) wid FROM members a JOIN members b ON b.workspace_id=a.workspace_id WHERE a.user_id=? AND b.user_id=?",(uid,other)).fetchone()["wid"]
            cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,created_by,created_at) VALUES(?,?,?,?,?,?,?)",(int(shared or 0),name,1,1,"",uid,core.now()))
            cid=cur.lastrowid
            c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,uid,core.now()))
            c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,other,core.now()))
    return out({"channel_id":int(cid)})
@routes.post("/api/files")
async def upload_file(req):
    if not req.content_type.startswith("multipart/form-data"): core.fail(400,"multipart required")
    try: form=await req.post()
    except Exception: core.fail(400,"invalid multipart")
    part=form.get("file")
    if not isinstance(part,web.FileField) or not part.filename: core.fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760: core.fail(413,"file too large")
    created=core.now(); ct=part.content_type or "application/octet-stream"
    with core.tx() as c:
        cur=c.execute("INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)",(req["user"]["id"],part.filename,ct,len(data),data,created))
        fid=cur.lastrowid
    return out({"file":core.file_obj(core._CONN.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone())},201)
@routes.get("/api/files/{id:[0-9]+}")
async def get_file(req):
    r=core._CONN.execute("SELECT * FROM files WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: core.fail(404,"unknown file")
    if not core.can_read_file(r,req["user"]["id"]): core.fail(403,"forbidden")
    return out({"file":core.file_obj(r)})
@routes.get("/api/files/{id:[0-9]+}/download")
async def download_file(req):
    r=core._CONN.execute("SELECT * FROM files WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: core.fail(404,"unknown file")
    if not core.can_read_file(r,req["user"]["id"]): return out({"error":"forbidden"},403)
    name="".join(ch if 32<=ord(ch)<=126 and ch not in "\"\\" else "_" for ch in r["filename"])
    return web.Response(body=r["data"],headers={"Content-Type":r["content_type"],"Content-Disposition":f'attachment; filename="{name}"'})
@routes.get("/api/workspaces/{slug}/members")
async def members(req):
    w=core.get_ws(req.match_info["slug"])
    if not core.role_of(req["user"]["id"],w["id"]): core.fail(403,"forbidden")
    return out({"members":[core.member_obj(x) for x in core._CONN.execute("SELECT * FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],))]})
@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer(req):
    w=core.get_ws(req.match_info["slug"])
    if core.role_of(req["user"]["id"],w["id"])!="owner": core.fail(403,"forbidden")
    b=core.parse_body(await req.read()); uid=core.as_id(b.get("new_owner_id"))
    if uid is None: core.fail(400,"invalid owner")
    target=core._CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone()
    if not target or target["role"]!="admin": core.fail(400,"target must be admin")
    with core.tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],req["user"]["id"]))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],uid))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(uid,w["id"]))
    return out({"workspace":core.ws_obj(core.get_ws(w["slug"])),"member":core.member_obj(core._CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone())})
@routes.post("/api/workspaces/{slug}/invitations")
async def create_inv(req):
    w=core.get_ws(req.match_info["slug"]); role=core.role_of(req["user"]["id"],w["id"])
    if role not in ("owner","admin"): core.fail(403,"forbidden")
    b=core.parse_body(await req.read())
    maxu=1 if b.get("max_uses") is None else b.get("max_uses")
    if not core.is_int(maxu) or maxu<1: core.fail(400,"invalid invitation")
    if "expires_in_seconds" in b and b["expires_in_seconds"] is not None and not core.is_int(b["expires_in_seconds"]): core.fail(400,"invalid invitation")
    iid=core.as_id(b.get("invited_user_id")) if b.get("invited_user_id") is not None else None
    if b.get("invited_user_id") is not None and iid is None: core.fail(400,"invalid invited user")
    if b.get("invited_username") is not None and not isinstance(b["invited_username"],str): core.fail(400,"invalid invited username")
    iu=core._CONN.execute("SELECT * FROM users WHERE id=?",(iid,)).fetchone() if iid else None
    un=b.get("invited_username"); uu=core._CONN.execute("SELECT * FROM users WHERE username=?",(un,)).fetchone() if isinstance(un,str) else None
    if (iid and not iu) or (un is not None and not uu): core.fail(404,"unknown invited user")
    if iu and uu and iu["id"]!=uu["id"]: core.fail(400,"conflicting target")
    target=iid or (uu["id"] if uu else None); maxu=1 if target else maxu
    import time
    exp=None if b.get("expires_in_seconds") is None else str(time.time()+b["expires_in_seconds"])
    code=secrets.token_hex(8)
    with core.tx() as c:c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,w["id"],req["user"]["id"],target,maxu,0,exp,core.now()))
    return out({"invitation":core.invitation_obj(core._CONN.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone())},201)
@routes.get("/api/workspaces/{slug}/invitations")
async def list_inv(req):
    w=core.get_ws(req.match_info["slug"]); role=core.role_of(req["user"]["id"],w["id"])
    if role not in ("owner","admin"): core.fail(403,"forbidden")
    import time
    rows=[r for r in core._CONN.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses",(w["id"],)) if r["expires_at"] is None or float(r["expires_at"])>time.time()]
    return out({"invitations":[core.invitation_obj(r) for r in rows]})
@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_inv(req):
    w=core.get_ws(req.match_info["slug"]); role=core.role_of(req["user"]["id"],w["id"])
    if role not in ("owner","admin"): core.fail(403,"forbidden")
    r=core._CONN.execute("SELECT code FROM invitations WHERE code=? AND workspace_id=?",(req.match_info["code"],w["id"])).fetchone()
    if not r: core.fail(404,"unknown invitation")
    core._CONN.execute("UPDATE invitations SET revoked=1 WHERE code=?",(r["code"],))
    return out({"deleted":True})
@routes.post("/api/invitations/{code}/accept")
async def accept_inv(req):
    import time
    r=core._CONN.execute("SELECT * FROM invitations WHERE code=?",(req.match_info["code"],)).fetchone()
    if not r or r["revoked"] or r["uses"]>=r["max_uses"] or (r["expires_at"] is not None and float(r["expires_at"])<=time.time()): core.fail(404,"unknown invitation")
    uid=req["user"]["id"]
    if r["invited_user_id"] is not None and int(r["invited_user_id"])!=uid: core.fail(403,"not invited")
    w=core._CONN.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
    existing=core._CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(r["workspace_id"],uid)).fetchone()
    if existing:return out({"workspace":core.ws_obj(w),"member":core.member_obj(existing)})
    with core.tx() as c:
        cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses",(r["code"],))
        if cur.rowcount!=1: core.fail(404,"unknown invitation")
        c.execute("INSERT INTO members VALUES(?,?,?,?)",(r["workspace_id"],uid,"member",core.now()))
    return out({"workspace":core.ws_obj(w),"member":core.member_obj(core._CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(r["workspace_id"],uid)).fetchone())})
@routes.get("/static/{name}")
async def static_file(req):
    name=req.match_info["name"]
    if "/" in name or name.startswith("."): return out({"error":"not found"},404)
    path="/app/static/"+name
    if not os.path.isfile(path): return out({"error":"not found"},404)
    return web.FileResponse(path,headers={"Cache-Control":"no-store"})
@routes.get("/")
async def index(req):
    p="/app/static/index.html"
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type="text/html")
    return web.Response(text="<html><body><h1>Huddle</h1></body></html>",content_type="text/html")
async def event_tail():
    pos=core._CONN.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]
    while True:
        try:
            rows=core._CONN.execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall()
            for row in rows:
                pos=row["seq"]
                try: frame=json.loads(row["payload"])
                except Exception: continue
                if row["channel_id"]==0:
                    for state in list(ALL): await state["queue"].put(frame)
                else:
                    for state in list(SOCKET_STATES):
                        if row["channel_id"] in state["channels"] and row["event_id"]>state["channels"][row["channel_id"]]:
                            state["channels"][row["channel_id"]]=row["event_id"]
                            await state["queue"].put(frame)
        except Exception:
            pass
        await asyncio.sleep(.05)
async def ws_writer(ws,q):
    while True:
        frame=await q.get()
        await ws.send_json(frame)
async def ws_handler(req):
    tok=req.query.get("token","")
    if tok.lower().startswith("bearer "): tok=tok[7:].strip()
    r=core._CONN.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(tok,)).fetchone()
    if not r: return out({"error":"unauthorized"},401)
    conn_id=f"{NODE}:{id(req)}"
    core._CONN.execute("INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)",(conn_id,int(r["id"]),NODE))
    ws=web.WebSocketResponse(); await ws.prepare(req)
    q=asyncio.Queue(); state={"ws":ws,"queue":q,"channels":{},"user_id":int(r["id"])}
    SOCKET_STATES.append(state); ALL.append(state); writer=asyncio.create_task(ws_writer(ws,q))
    try:
        async for msg in ws:
            if msg.type==WSMsgType.TEXT:
                try: b=json.loads(msg.data)
                except Exception:
                    await q.put({"type":"error","error":"invalid JSON"}); continue
                if not isinstance(b,dict) or b.get("type") not in ("subscribe","resume"):
                    await q.put({"type":"error","error":"unknown type"}); continue
                cid=core.as_id(b.get("channel_id"))
                if cid is None:
                    await q.put({"type":"error","error":"invalid channel_id"}); continue
                c=core._CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
                if not c:
                    await q.put({"type":"error","error":"unknown channel","channel_id":cid}); continue
                allowed=core.can_reach(c,int(r["id"]))
                if not allowed:
                    await q.put({"type":"error","error":"forbidden","channel_id":cid}); continue
                head=core.head(core._CONN,cid)
                if b["type"]=="subscribe":
                    if cid not in state["channels"]: state["channels"][cid]=head
                    await q.put({"type":"subscribed","channel_id":cid,"head_event_id":head})
                else:
                    since=b.get("since_event_id")
                    if not core.is_int(since):
                        await q.put({"type":"error","error":"invalid since_event_id","channel_id":cid}); continue
                    earliest=max(1,head-999)
                    if since<0 or since+1<earliest: await q.put({"type":"resume.gap","channel_id":cid,"earliest_event_id":earliest})
                    rows=core._CONN.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>=? ORDER BY event_id",(cid,max(earliest,since+1))).fetchall()
                    state["channels"][cid]=head
                    for row in rows: await q.put(json.loads(row["payload"]))
                    await q.put({"type":"resumed","channel_id":cid,"head_event_id":head})
            elif msg.type in (WSMsgType.CLOSE,WSMsgType.CLOSED,WSMsgType.ERROR): break
    finally:
        if state in SOCKET_STATES: SOCKET_STATES.remove(state)
        if state in ALL: ALL.remove(state)
        core._CONN.execute("DELETE FROM presence WHERE conn_id=?",(conn_id,))
        writer.cancel()
    return ws
SOCKET_STATES=[]
ALL=[]
WAKE=asyncio.Event()
async def startup(app):
    notify.start(WAKE)
    core.ON_COMMIT.append(notify.publish)
    app["tail_task"]=asyncio.create_task(event_tail())
async def cleanup(app):
    app["tail_task"].cancel()
app=web.Application(middlewares=[mw],client_max_size=67108864); app.add_routes(routes); app.router.add_get("/api/ws",ws_handler)
app.on_startup.append(startup); app.on_cleanup.append(cleanup)
if __name__=="__main__": web.run_app(app,host="127.0.0.1",port=PORT)

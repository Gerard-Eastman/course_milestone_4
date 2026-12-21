from aiohttp import web
import core
routes=web.RouteTableDef()
def getc(c,cid):
    r=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: core.fail(404,"channel not found")
    return r
def getw(c,wid):
    return c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()
def mr(c,wid,uid):
    return c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone()
def access(c,q,uid):
    if not core.can_access(c,q,uid): core.fail(403,"forbidden")
def cm(c,cid,uid):
    return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone()
def allowed(c,q,uid):
    r=mr(c,q["workspace_id"],uid)
    return bool(cm(c,q["id"],uid) or (r and r["role"] in ("owner","admin","member") and not q["is_private"] and not q["is_dm"]))
@routes.get("/api/workspaces/{slug}")
async def detail(req):
    c=core.db(); w=c.execute("SELECT * FROM workspaces WHERE slug=?",(req.match_info["slug"],)).fetchone()
    if not w: c.close(); core.fail(404,"workspace not found")
    uid=req["user"]["id"]; role=mr(c,w["id"],uid)
    if not role and w["join_mode"]=="invite_only": c.close(); core.fail(403,"not a member")
    incp=req.query.get("include_private","").lower() in ("1","true")
    inca=req.query.get("include_archived","").lower() in ("1","true")
    rows=c.execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(w["id"],)).fetchall()
    out=[]
    for q in rows:
        if q["is_archived"] and not inca: continue
        if q["is_private"] and not cm(c,q["id"],uid) and not (incp and role and role["role"] in ("owner","admin")): continue
        out.append(core.channel_obj(q))
    states=[core.read_state(c,uid,x["id"]) for x in rows if any(y["id"]==x["id"] for y in out)]
    c.close(); return web.json_response({"workspace":core.ws_obj(w),"channels":out,"read_state":states})
@routes.patch("/api/channels/{id:[0-9]+}")
async def patch(req):
    c=core.db(); q=getc(c,int(req.match_info["id"])); w=getw(c,q["workspace_id"]); uid=req["user"]["id"]
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    r=mr(c,w["id"],uid)
    if not (cm(c,q["id"],uid) or (r and r["role"]=="owner")): c.close(); core.fail(403,"forbidden")
    b=await core.parse_body(req)
    if "topic" in b and (b["topic"] is None or not isinstance(b["topic"],str) or len(b["topic"])>250): c.close(); core.fail(400,"invalid topic")
    if "topic" in b:
        with core.tx(c):
            c.execute("UPDATE channels SET topic=? WHERE id=?", (b["topic"],q["id"])); q=getc(c,q["id"])
            core.emit(c,q["id"],"channel.updated",{"channel":core.channel_obj(q)})
    c.close(); return web.json_response({"channel":core.channel_obj(q)})
@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave(req):
    c=core.db(); q=getc(c,int(req.match_info["id"])); uid=req["user"]["id"]
    with core.tx(c):
        cur=c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(q["id"],uid))
        if cur.rowcount:
            u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            core.emit(c,q["id"],"member.left",{"user_id":uid,"user":core.user_obj(u)})
    c.close(); return web.json_response({"channel":core.channel_obj(q)})
@routes.get("/api/channels/{id:[0-9]+}/members")
async def members(req):
    c=core.db(); q=getc(c,int(req.match_info["id"]))
    if not allowed(c,q,req["user"]["id"]): c.close(); core.fail(403,"forbidden")
    rows=c.execute("SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id",(q["id"],)).fetchall(); c.close()
    return web.json_response({"members":[core.user_obj(x) for x in rows]})
async def setarchive(req,val):
    c=core.db(); q=getc(c,int(req.match_info["id"])); w=getw(c,q["workspace_id"]); r=mr(c,w["id"],req["user"]["id"])
    if not r or r["role"]!="owner": c.close(); core.fail(403,"forbidden")
    changed=bool(q["is_archived"]) != bool(val)
    with core.tx(c):
        if changed:
            c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(val),q["id"])); q=getc(c,q["id"])
            kind="channel.archived" if val else "channel.unarchived"
            core.emit(c,q["id"],kind,{"channel":core.channel_obj(q)})
    c.close(); return web.json_response({"channel":core.channel_obj(q)})
@routes.post("/api/channels/{id:[0-9]+}/archive")
async def archive(req): return await setarchive(req,True)
@routes.post("/api/channels/{id:[0-9]+}/unarchive")
async def unarchive(req): return await setarchive(req,False)

@routes.get("/api/channels/{id:[0-9]+}/read")
async def get_read(req):
    c=core.db(); q=getc(c,int(req.match_info["id"])); access(c,q,req["user"]["id"]); out=core.read_state(c,req["user"]["id"],q["id"]); c.close(); return web.json_response({"read_state":out})
@routes.post("/api/channels/{id:[0-9]+}/read")
async def post_read(req):
    c=core.db(); q=getc(c,int(req.match_info["id"])); access(c,q,req["user"]["id"]); b=await core.parse_body(req); n=b.get("last_read_event_id")
    if not core.is_int(n) or n<0: c.close(); core.fail(400,"invalid read state")
    old=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(req["user"]["id"],q["id"])).fetchone()
    head=core.head(c,q["id"])
    if old and old["last_read_event_id"]>head and n<=head:
        with core.tx(c): c.execute("UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?",(n,req["user"]["id"],q["id"]))
    elif not old or n>old["last_read_event_id"]:
        with core.tx(c): c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(req["user"]["id"],q["id"],n))
    out=core.read_state(c,req["user"]["id"],q["id"]); c.close(); return web.json_response({"read_state":out})

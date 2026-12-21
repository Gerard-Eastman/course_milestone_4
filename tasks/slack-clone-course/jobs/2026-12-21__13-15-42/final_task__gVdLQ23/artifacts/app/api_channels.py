from aiohttp import web
from core import db, tx, fail, now, channel_obj, role_of, can_access, emit, read_state, parse_body, user_obj
routes=web.RouteTableDef()

def getc(c,cid):
    r=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: fail(404,"channel not found")
    return r

@routes.post("/api/channels/{id:[0-9]+}/join")
async def join(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=getc(c,cid)
    if ch["is_archived"]:
        c.close(); fail(423,"channel is archived")
    in_channel = c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone() is not None
    if ch["is_dm"]:
        c.close()
        if not in_channel: fail(403,"forbidden")
        return web.json_response({"channel":channel_obj(ch)})
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    role=role_of(c,w["id"],uid)
    if ch["is_private"]:
        c.close()
        if in_channel: return web.json_response({"channel":channel_obj(ch)})
        fail(403,"forbidden")
    if role is None:
        if w["join_mode"]!="open":
            c.close(); fail(403,"forbidden")
        with tx(c):
            c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
        role="member"
    if role=="guest":
        c.close(); fail(403,"forbidden")
    joined=False
    if not in_channel:
        with tx(c):
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,now()))
            joined=True
            ur=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            emit(c,cid,"member.joined",{"user_id":uid,"user":user_obj(ur)})
    out=channel_obj(ch); c.close(); return web.json_response({"channel":out})


@routes.patch("/api/channels/{id:[0-9]+}")
async def patch_channel(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=getc(c,cid)
    if ch["is_archived"]:
        c.close(); fail(423,"channel is archived")
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if not (c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone() or w["owner_id"]==uid):
        c.close(); fail(403,"forbidden")
    b=await __import__("core").parse_body(request)
    if "topic" in b and b["topic"] is not None:
        if not isinstance(b["topic"],str) or len(b["topic"])>250:
            c.close(); fail(400,"invalid topic")
        with tx(c):
            c.execute("UPDATE channels SET topic=? WHERE id=?",(b["topic"],cid))
            after=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            emit(c,cid,"channel.updated",{"channel":channel_obj(after)})
    elif "topic" in b and b["topic"] is None:
        c.close(); fail(400,"invalid topic")
    ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone(); c.close()
    return web.json_response({"channel":channel_obj(ch)})

@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=getc(c,cid)
    existed=c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone()
    with tx(c):
        c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid))
        if existed:
            ur=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            emit(c,cid,"member.left",{"user_id":uid,"user":user_obj(ur)})
    c.close(); return web.json_response({"channel":channel_obj(ch)})

@routes.get("/api/channels/{id:[0-9]+}/members")
async def channel_members(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=getc(c,cid)
    if not can_access(c,cid,uid): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=? ORDER BY u.id",(cid,)).fetchall()
    out=[__import__("core").user_obj(x) for x in rows]; c.close()
    return web.json_response({"members":out})

async def _archive(request, value):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=getc(c,cid)
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if w["owner_id"]!=uid: c.close(); fail(403,"forbidden")
    changed=bool(ch["is_archived"]) != bool(value)
    with tx(c):
        c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),cid))
        if changed:
            after=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
            emit(c,cid,"channel.archived" if value else "channel.unarchived",{"channel":channel_obj(after)})
    ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone(); c.close()
    return web.json_response({"channel":channel_obj(ch)})

@routes.post("/api/channels/{id:[0-9]+}/archive")
async def archive(request):
    return await _archive(request, True)

@routes.post("/api/channels/{id:[0-9]+}/unarchive")
async def unarchive(request):
    return await _archive(request, False)


@routes.get("/api/channels/{id:[0-9]+}/read")
async def get_read(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); getc(c,cid)
    if not can_access(c,cid,uid):
        c.close(); fail(403,"forbidden")
    out=read_state(c,uid,cid); c.close()
    return web.json_response({"read_state":out})

@routes.post("/api/channels/{id:[0-9]+}/read")
async def post_read(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); getc(c,cid)
    if not can_access(c,cid,uid):
        c.close(); fail(403,"forbidden")
    b=await parse_body(request); value=b.get("last_read_event_id")
    if not isinstance(value,int) or isinstance(value,bool) or value<0:
        c.close(); fail(400,"invalid last_read_event_id")
    old=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone()
    prior=int(old["last_read_event_id"]) if old else 0
    value=max(prior,value)
    with tx(c):
        c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(uid,cid,value))
    out=read_state(c,uid,cid); c.close()
    return web.json_response({"read_state":out})

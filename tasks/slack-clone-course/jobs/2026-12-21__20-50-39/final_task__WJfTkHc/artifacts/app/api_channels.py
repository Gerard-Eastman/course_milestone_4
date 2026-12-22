from aiohttp import web
from core import *
from core import routes, response

@routes.post("/api/channels/{id:[0-9]+}/join")
async def join_channel(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]
    with tx() as c:
        ch=get_channel(c,cid)
        not_archived(ch)
        if ch["is_private"]:
            if is_ch_member(c,cid,uid):
                return response({"channel":channel_obj(ch)})
            fail(403,"forbidden")
        role=role_of(c,ch["workspace_id"],uid)
        if not role:
            ws=c.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
            if ws["join_mode"]!="open": fail(403,"forbidden")
            c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(ch["workspace_id"],uid,"member",now()))
            role="member"
        if role=="guest": fail(403,"forbidden")
        if not is_ch_member(c,cid,uid):
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,now()))
            emit(c,cid,"member.joined",{"user_id":uid,"user":user_obj(user_by_id(c,uid))})
        ch=get_channel(c,cid)
    return response({"channel":channel_obj(ch)})

@routes.patch("/api/channels/{id:[0-9]+}")
async def patch_channel(request):
    cid=int(request.match_info["id"])
    with tx() as c:
        ch=get_channel(c,cid); uid=request["user"]["id"]; ws=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
        if ch["is_archived"]: fail(423,"channel is archived")
        if not is_ch_member(c,cid,uid) and ws["owner_id"]!=uid: fail(403,"forbidden")
        b=await parse_body(request)
        if "topic" in b:
            if b["topic"] is None or not isinstance(b["topic"],str) or len(b["topic"])>250: fail(400,"invalid topic")
            c.execute("UPDATE channels SET topic=? WHERE id=?",(b["topic"],cid))
        ch=get_channel(c,cid)
        emit(c,cid,"channel.updated",{"channel":channel_obj(ch)})
    return response({"channel":channel_obj(ch)})

@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave_channel(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]
    c=db(); ch=get_channel(c,cid)
    if not can_reach(c,cid,uid): c.close(); fail(404,"channel not found")
    c.close()
    with tx() as c:
        cur=c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid))
        ch=get_channel(c,cid)
        if cur.rowcount:
            emit(c,cid,"member.left",{"user_id":uid,"user":user_obj(user_by_id(c,uid))})
    return response({"channel":channel_obj(ch)})

@routes.get("/api/channels/{id:[0-9]+}/members")
async def channel_members(request):
    cid=int(request.match_info["id"]); c=db(); ch=get_channel(c,cid); need_access(c,cid,request["user"]["id"])
    rows=c.execute("SELECT u.* FROM channel_members m JOIN users u ON u.id=m.user_id WHERE m.channel_id=? ORDER BY u.id",(cid,)).fetchall(); c.close()
    return response({"members":[user_obj(x) for x in rows]})

async def _archive(request, value):
    cid=int(request.match_info["id"])
    with tx() as c:
        ch=get_channel(c,cid); ws=c.execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
        if ws["owner_id"]!=request["user"]["id"]: fail(403,"forbidden")
        changed=bool(ch["is_archived"]) != bool(value)
        c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),cid)); ch=get_channel(c,cid)
        if changed:
            emit(c,cid,"channel.archived" if value else "channel.unarchived",{"channel":channel_obj(ch)})
    return response({"channel":channel_obj(ch)})

@routes.post("/api/channels/{id:[0-9]+}/archive")
async def archive_channel(request): return await _archive(request,True)

@routes.post("/api/channels/{id:[0-9]+}/unarchive")
async def unarchive_channel(request): return await _archive(request,False)

@routes.get("/api/channels/{id:[0-9]+}/read")
async def get_read(request):
    cid=int(request.match_info["id"]); c=db(); get_channel(c,cid); need_access(c,cid,request["user"]["id"]); x=read_state(c,request["user"]["id"],cid); c.close()
    return response({"read_state":x})

@routes.post("/api/channels/{id:[0-9]+}/read")
async def post_read(request):
    cid=int(request.match_info["id"]); b=await parse_body(request); n=b.get("last_read_event_id")
    if not is_int(n) or n<0: fail(400,"invalid last_read_event_id")
    with tx() as c:
        get_channel(c,cid); need_access(c,cid,request["user"]["id"])
        old=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(request["user"]["id"],cid)).fetchone()
        if not old: c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)",(request["user"]["id"],cid,n))
        elif n>old["last_read_event_id"]: c.execute("UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?",(n,request["user"]["id"],cid))
        x=read_state(c,request["user"]["id"],cid)
    return response({"read_state":x})

import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,channel_obj,get_ws,get_channel,role_of,is_ch_member,emit,user_obj
routes=web.RouteTableDef()
@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=role_of(uid,w["id"])
    if role is None: fail(403,"forbidden")
    if role=="guest": fail(403,"forbidden")
    b=await parse_body(request); private=b.get("is_private",False)
    if private is None: private=False
    if role=="member" and private is True: fail(403,"forbidden")
    name=b.get("name"); topic=b.get("topic","")
    if topic is None: topic=""
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name): fail(400,"invalid channel name")
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,"invalid channel")
    t=now()
    with tx() as c:
        q=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(w["id"],name,int(private),0,topic,0,uid,t)); cid=q.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
    return web.json_response({"channel":channel_obj(get_channel(cid))},status=201)
@routes.post("/api/channels/{id}/join")
async def join(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); uid=request["user"]["id"]
    if ch["is_archived"]: fail(423,"channel is archived")
    if ch["is_dm"]:
        if not is_ch_member(uid,ch["id"]): fail(403,"private channel")
        return web.json_response({"channel":channel_obj(ch)})
    w=db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone(); role=role_of(uid,w["id"])
    if ch["is_private"] and not is_ch_member(uid,ch["id"]): fail(403,"private channel")
    if not role:
        if w["join_mode"]!="open" or ch["is_private"]: fail(403,"not a member")
        with tx() as c:c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
    if role=="guest": fail(403,"forbidden")
    if not is_ch_member(uid,ch["id"]):
        with tx() as c:
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],uid,now()))
            emit(c,ch["id"],"member.joined",{"user_id":uid,"user":user_obj(db().execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone())})
    return web.json_response({"channel":channel_obj(get_channel(ch["id"]))})
@routes.patch("/api/channels/{id}")
async def patch_channel(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); uid=request["user"]["id"]; w=db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if ch["is_archived"]: fail(423,"channel is archived")
    if uid!=w["owner_id"] and not is_ch_member(uid,ch["id"]): fail(403,"forbidden")
    b=await parse_body(request)
    if "topic" in b:
        if b["topic"] is None or not isinstance(b["topic"],str) or len(b["topic"])>250: fail(400,"invalid topic")
        with tx() as c:
            c.execute("UPDATE channels SET topic=? WHERE id=?",(b["topic"],ch["id"]))
            emit(c,ch["id"],"channel.updated",{"channel":channel_obj(get_channel(ch["id"]))})
    return web.json_response({"channel":channel_obj(get_channel(ch["id"]))})
@routes.post("/api/channels/{id}/leave")
async def leave(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw))
    with tx() as c:
        cur=c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],request["user"]["id"]))
        if cur.rowcount:
            emit(c,ch["id"],"member.left",{"user_id":request["user"]["id"],"user":user_obj(db().execute("SELECT * FROM users WHERE id=?",(request["user"]["id"],)).fetchone())})
    return web.json_response({"channel":channel_obj(ch)})
@routes.get("/api/channels/{id}/members")
async def channel_members(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw))
    from core import need_access
    need_access(request["user"]["id"],ch["id"])
    rows=db().execute("SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id",(ch["id"],)).fetchall()
    return web.json_response({"members":[user_obj(x) for x in rows]})
@routes.post("/api/channels/{id}/archive")
async def archive(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); w=db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if request["user"]["id"]!=w["owner_id"]: fail(403,"forbidden")
    with tx() as c:
        cur=c.execute("UPDATE channels SET is_archived=1 WHERE id=? AND is_archived=0",(ch["id"],))
        if cur.rowcount: emit(c,ch["id"],"channel.archived",{"channel":channel_obj(get_channel(ch["id"]))})
    return web.json_response({"channel":channel_obj(get_channel(ch["id"]))})
@routes.post("/api/channels/{id}/unarchive")
async def unarchive(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); w=db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if request["user"]["id"]!=w["owner_id"]: fail(403,"forbidden")
    with tx() as c:
        cur=c.execute("UPDATE channels SET is_archived=0 WHERE id=? AND is_archived=1",(ch["id"],))
        if cur.rowcount: emit(c,ch["id"],"channel.unarchived",{"channel":channel_obj(get_channel(ch["id"]))})
    return web.json_response({"channel":channel_obj(get_channel(ch["id"]))})

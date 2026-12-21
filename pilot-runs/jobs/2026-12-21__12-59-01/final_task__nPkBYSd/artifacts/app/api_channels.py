import re
from aiohttp import web
from core import _CONN,tx,now,parse_body,fail,as_id,channel_obj,get_ws,get_channel,role_of,is_ch_member,emit,user_obj,not_archived,need_access
routes=web.RouteTableDef()
@routes.post("/api/workspaces/{slug}/channels")
async def create(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=role_of(uid,w["id"])
    if role not in ("owner","admin","member"): fail(403,"forbidden")
    b=await parse_body(request); name=b.get("name"); private=b.get("is_private",False); topic=b.get("topic","")
    if private is None: private=False
    if topic is None: topic=""
    if private and role=="member": fail(403,"forbidden")
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name): fail(400,"invalid name")
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,"invalid channel")
    if _CONN.execute("SELECT 1 FROM channels WHERE workspace_id=? AND name=?",(w["id"],name)).fetchone(): fail(409,"channel exists")
    t=now()
    with tx() as c:
        c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(w["id"],name,int(private),0,topic,0,uid,t))
        cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
    return web.json_response({"channel":channel_obj(get_channel(cid))},status=201)
@routes.post("/api/channels/{id}/join")
async def join(request):
    cid=as_id(request.match_info["id"]); c=get_channel(cid); not_archived(c)
    uid=request["user"]["id"]
    if c["is_dm"]:
        if not is_ch_member(uid,cid): fail(403,"not a DM member")
        return web.json_response({"channel":channel_obj(c)})
    w=_CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone(); role=role_of(uid,w["id"])
    if c["is_private"]:
        if is_ch_member(uid,cid): return web.json_response({"channel":channel_obj(c)})
        fail(403,"private channel")
    if not role:
        if w["join_mode"]!="open": fail(403,"not a member")
        with tx() as db: db.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
        role="member"
    if role=="guest": fail(403,"guest cannot join")
    if not is_ch_member(uid,cid):
        with tx() as db:
            db.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,now()))
            emit(db,cid,"member.joined",{"user_id":uid,"user":user_obj(_CONN.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone())})
    return web.json_response({"channel":channel_obj(c)})

@routes.patch("/api/channels/{id}")
async def patch_channel(request):
    cid=as_id(request.match_info["id"]); c=get_channel(cid); not_archived(c); uid=request["user"]["id"]
    w=_CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if not is_ch_member(uid,cid) and w["owner_id"]!=uid: fail(403,"forbidden")
    b=await parse_body(request)
    if "topic" in b and b["topic"] is not None:
        if not isinstance(b["topic"],str) or len(b["topic"])>250: fail(400,"invalid topic")
        with tx() as db:
            db.execute("UPDATE channels SET topic=? WHERE id=?", (b["topic"],cid))
            emit(db,cid,"channel.updated",{"channel":channel_obj(get_channel(cid))})
    elif "topic" in b and b["topic"] is None: fail(400,"invalid topic")
    return web.json_response({"channel":channel_obj(get_channel(cid))})

@routes.post("/api/channels/{id}/leave")
async def leave(request):
    cid=as_id(request.match_info["id"]); c=get_channel(cid); uid=request["user"]["id"]
    with tx() as db:
        removed=db.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).rowcount
        if removed:
            emit(db,cid,"member.left",{"user_id":uid,"user":user_obj(_CONN.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone())})
    return web.json_response({"channel":channel_obj(get_channel(cid))})

@routes.get("/api/channels/{id}/members")
async def channel_members(request):
    cid=as_id(request.match_info["id"]); c=get_channel(cid)
    need_access(request["user"]["id"],cid)
    rows=_CONN.execute("SELECT u.* FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=? ORDER BY u.id",(cid,)).fetchall()
    return web.json_response({"members":[user_obj(r) for r in rows]})

async def _archive(request, value):
    cid=as_id(request.match_info["id"]); c=get_channel(cid); uid=request["user"]["id"]
    w=_CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if w["owner_id"]!=uid: fail(403,"forbidden")
    if bool(c["is_archived"])==bool(value): return web.json_response({"channel":channel_obj(c)})
    with tx() as db:
        db.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),cid))
        kind="channel.archived" if value else "channel.unarchived"
        emit(db,cid,kind,{"channel":channel_obj(get_channel(cid))})
    return web.json_response({"channel":channel_obj(get_channel(cid))})
@routes.post("/api/channels/{id}/archive")
async def archive(request): return await _archive(request,True)
@routes.post("/api/channels/{id}/unarchive")
async def unarchive(request): return await _archive(request,False)

@routes.get("/api/channels/{id}/read")
async def get_read(request):
    cid=as_id(request.match_info["id"]); need_access(request["user"]["id"],cid)
    return web.json_response({"read_state":__import__("core").read_state(request["user"]["id"],cid)})
@routes.post("/api/channels/{id}/read")
async def post_read(request):
    cid=as_id(request.match_info["id"]); need_access(request["user"]["id"],cid)
    b=await parse_body(request); n=b.get("last_read_event_id")
    if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,"invalid read state")
    old=_CONN.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(request["user"]["id"],cid)).fetchone()
    prev=old["last_read_event_id"] if old else 0
    if n>prev:
        with tx() as db: db.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(request["user"]["id"],cid,n))
    return web.json_response({"read_state":__import__("core").read_state(request["user"]["id"],cid)})

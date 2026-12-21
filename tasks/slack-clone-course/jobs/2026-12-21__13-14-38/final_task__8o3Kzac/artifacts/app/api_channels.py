import re
from aiohttp import web
import core

routes=web.RouteTableDef()

@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(request):
    ws=core.get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=core.role_of(uid,ws["id"])
    if role is None or role=="guest": core.fail(403,"forbidden")
    b=await core.parse_body(request); name=b.get("name"); private=b.get("is_private",False); topic=b.get("topic","")
    if private is None: private=False
    if topic is None: topic=""
    if private is True and role not in ("owner","admin"): core.fail(403,"forbidden")
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name): core.fail(400,"invalid name")
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: core.fail(400,"invalid channel")
    with core.tx() as c:
        if c.execute("SELECT 1 FROM channels WHERE workspace_id=? AND name=?",(ws["id"],name)).fetchone(): core.fail(409,"channel exists")
        t=core.now(); cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,topic,created_by,created_at) VALUES(?,?,?,?,?,?)",(ws["id"],name,int(private),topic,uid,t)); cid=cur.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t)); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return web.json_response({"channel":core.channel_obj(ch)},status=201)

@routes.post("/api/channels/{id}/join")
async def join(request):
    cid=core.as_id(request.match_info["id"])
    ch=core.get_channel(cid)
    core.not_archived(ch)
    uid=request["user"]["id"]
    wsrow=core.db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if ch["is_dm"]:
        if not core.is_ch_member(uid,cid): core.fail(403,"forbidden")
        if not core.is_ch_member(uid,cid):
            with core.tx() as c: c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,core.now()))
        return web.json_response({"channel":core.channel_obj(ch)})
    ws=core.get_ws(wsrow["slug"])
    if ch["is_private"]:
        if core.is_ch_member(uid,cid):
            return web.json_response({"channel":core.channel_obj(ch)})
        core.fail(403,"forbidden")
    role=core.role_of(uid,ws["id"])
    if role is None:
        if ws["join_mode"]!="open":
            core.fail(403,"forbidden")
        with core.tx() as c:
            t=core.now()
            c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(ws["id"],uid,"member",t))
    elif role=="guest":
        core.fail(403,"forbidden")
    if not core.is_ch_member(uid,cid):
        with core.tx() as c:
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,core.now()))
    return web.json_response({"channel":core.channel_obj(ch)})

@routes.patch("/api/channels/{id}")
async def patch_channel(request):
    cid=core.as_id(request.match_info["id"]); ch=core.get_channel(cid); uid=request["user"]["id"]
    if ch["is_archived"]: core.fail(423,"channel is archived")
    ws=core.db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if not core.is_ch_member(uid,cid) and ws["owner_id"]!=uid: core.fail(403,"forbidden")
    b=await core.parse_body(request)
    if "topic" in b and (b["topic"] is None or not isinstance(b["topic"],str) or len(b["topic"])>250): core.fail(400,"invalid topic")
    if "topic" in b:
        with core.tx() as c: c.execute("UPDATE channels SET topic=? WHERE id=?", (b["topic"],cid))
    return web.json_response({"channel":core.channel_obj(core.get_channel(cid))})

@routes.post("/api/channels/{id}/leave")
async def leave(request):
    cid=core.as_id(request.match_info["id"]); ch=core.get_channel(cid); uid=request["user"]["id"]
    with core.tx() as c: c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid))
    return web.json_response({"channel":core.channel_obj(ch)})

@routes.get("/api/channels/{id}/members")
async def channel_members(request):
    cid=core.as_id(request.match_info["id"]); ch=core.get_channel(cid); core.need_access(request["user"]["id"],cid)
    rows=core.db().execute("SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id",(cid,)).fetchall()
    return web.json_response({"members":[core.user_obj(x) for x in rows]})

async def _archive(request, value):
    cid=core.as_id(request.match_info["id"]); ch=core.get_channel(cid); ws=core.db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if ws["owner_id"]!=request["user"]["id"]: core.fail(403,"forbidden")
    with core.tx() as c: c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),cid))
    return web.json_response({"channel":core.channel_obj(core.get_channel(cid))})

@routes.post("/api/channels/{id}/archive")
async def archive(request): return await _archive(request,True)

@routes.post("/api/channels/{id}/unarchive")
async def unarchive(request): return await _archive(request,False)

@routes.get("/api/channels/{id}/read")
async def get_read(request):
    cid=core.as_id(request.match_info["id"]); core.get_channel(cid); core.need_access(request["user"]["id"],cid)
    return web.json_response({"read_state":core.read_state(request["user"]["id"],cid)})

@routes.post("/api/channels/{id}/read")
async def post_read(request):
    cid=core.as_id(request.match_info["id"]); core.get_channel(cid); core.need_access(request["user"]["id"],cid); b=await core.parse_body(request)
    n=b.get("last_read_event_id")
    if not core.is_int(n) or n<0: core.fail(400,"invalid read state")
    old=core.db().execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(request["user"]["id"],cid)).fetchone()
    previous=int(old["last_read_event_id"]) if old else 0
    head=core.head(cid)
    if previous > head:
        previous=0
        with core.tx() as c:
            c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=0",(request["user"]["id"],cid))
    if n > previous:
        with core.tx() as c:
            c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(request["user"]["id"],cid,n))
    return web.json_response({"read_state":core.read_state(request["user"]["id"],cid)})

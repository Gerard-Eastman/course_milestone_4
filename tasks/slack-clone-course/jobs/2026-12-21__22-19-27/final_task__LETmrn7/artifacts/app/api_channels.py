import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,channel_obj,get_ws,get_channel,role_of,is_ch_member,member_obj,emit,user_obj,not_archived
routes=web.RouteTableDef()
def uid(r): return int(r["user"]["id"])
@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(request):
    b=await parse_body(request); name=b.get("name"); private=b.get("is_private",False); topic=b.get("topic","")
    c=db(); w=get_ws(c,request.match_info["slug"]); role=role_of(c,w["id"],uid(request))
    if role=="guest" or not role or (private is True and role not in ("owner","admin")): c.close(); fail(403,"forbidden")
    if private is None: private=False
    if topic is None: topic=""
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: c.close(); fail(400,"invalid channel")
    if c.execute("SELECT 1 FROM channels WHERE workspace_id=? AND name=?",(w["id"],name)).fetchone(): c.close(); fail(409,"channel exists")
    with tx(c):
        t=now(); x=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(w["id"],name,int(private),0,topic,0,uid(request),t)); cid=x.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid(request),t))
    ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone(); c.close()
    return web.json_response({"channel":channel_obj(ch)},status=201)
@routes.post("/api/channels/{id:[0-9]+}/join")
async def join(request):
    c=db(); ch=not_archived(get_channel(c,int(request.match_info["id"]))); u=uid(request)
    if ch["is_dm"]:
        if not is_ch_member(c,ch["id"],u):
            c.close(); fail(403,"forbidden")
        c.close(); return web.json_response({"channel":channel_obj(ch)})
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone(); role=role_of(c,w["id"],u)
    if ch["is_private"] and not is_ch_member(c,ch["id"],u): c.close(); fail(403,"forbidden")
    if not role:
        if w["join_mode"]!="open" or ch["is_private"]: c.close(); fail(403,"forbidden")
        with tx(c):
            t=now(); c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],u,"member",t))
    if role=="guest": c.close(); fail(403,"forbidden")
    if not is_ch_member(c,ch["id"],u):
        with tx(c):
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],u,now()))
            emit(c,ch["id"],"member.joined",{"user_id":u,"user":user_obj(request["user"])})
    ch=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone(); c.close()
    return web.json_response({"channel":channel_obj(ch)})

@routes.patch("/api/channels/{id:[0-9]+}")
async def patch_channel(request):
    b=await parse_body(request); c=db(); ch=not_archived(get_channel(c,int(request.match_info["id"]))); w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone(); u=uid(request)
    if not is_ch_member(c,ch["id"],u) and int(w["owner_id"])!=u: c.close(); fail(403,"forbidden")
    topic=b.get("topic",ch["topic"])
    if topic is None or not isinstance(topic,str) or len(topic)>250: c.close(); fail(400,"invalid topic")
    with tx(c):
        c.execute("UPDATE channels SET topic=? WHERE id=?",(topic,ch["id"]))
        r=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
        emit(c,ch["id"],"channel.updated",{"channel":channel_obj(r)})
    r=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone(); c.close(); return web.json_response({"channel":channel_obj(r)})

@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave(request):
    c=db(); ch=get_channel(c,int(request.match_info["id"])); u=uid(request)
    if not __import__("core").can_reach(c,ch,u):
        c.close(); fail(404,"channel not found")
    with tx(c):
        removed=c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],u)).rowcount
        if removed:
            emit(c,ch["id"],"member.left",{"user_id":u,"user":user_obj(request["user"])})
    c.close(); return web.json_response({"channel":channel_obj(ch)})

@routes.get("/api/channels/{id:[0-9]+}/members")
async def channel_members(request):
    c=db(); ch=get_channel(c,int(request.match_info["id"]))
    if not __import__("core").can_access(c,ch["id"],uid(request)): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY user_id",(ch["id"],)).fetchall()
    out=[user_obj(__import__("core").user_by_id(c,x["user_id"])) for x in rows]; c.close()
    return web.json_response({"members":out})

async def set_archive(request, value):
    c=db(); ch=get_channel(c,int(request.match_info["id"])); w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if int(w["owner_id"])!=uid(request): c.close(); fail(403,"forbidden")
    changed=bool(int(ch["is_archived"]) != int(value))
    with tx(c):
        c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),ch["id"]))
        r=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
        if changed:
            emit(c,ch["id"],"channel.archived" if value else "channel.unarchived",{"channel":channel_obj(r)})
    r=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone(); c.close(); return web.json_response({"channel":channel_obj(r)})
@routes.post("/api/channels/{id:[0-9]+}/archive")
async def archive(request): return await set_archive(request,True)
@routes.post("/api/channels/{id:[0-9]+}/unarchive")
async def unarchive(request): return await set_archive(request,False)

@routes.get("/api/channels/{id:[0-9]+}/read")
async def get_read(request):
    c=db(); ch=get_channel(c,int(request.match_info["id"])); __import__("core").need_access(c,ch["id"],uid(request)); out=__import__("core").read_state(c,uid(request),ch["id"]); c.close(); return web.json_response({"read_state":out})

@routes.post("/api/channels/{id:[0-9]+}/read")
async def post_read(request):
    b=await parse_body(request); n=b.get("last_read_event_id")
    if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,"invalid read state")
    c=db(); ch=get_channel(c,int(request.match_info["id"])); __import__("core").need_access(c,ch["id"],uid(request))
    old=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid(request),ch["id"])).fetchone()
    if not old or n>int(old["last_read_event_id"]):
        with tx(c): c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(uid(request),ch["id"],n))
    out=__import__("core").read_state(c,uid(request),ch["id"]); c.close(); return web.json_response({"read_state":out})

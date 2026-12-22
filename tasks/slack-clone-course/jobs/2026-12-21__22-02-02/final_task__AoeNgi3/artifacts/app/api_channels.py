import re
from core import *
from server import routes,json_response
@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=role_of(uid,w["id"])
    if role not in ("owner","admin","member"): fail(403,"forbidden")
    b=parse_body(request); name=b.get("name"); private=b.get("is_private",False); topic=b.get("topic","")
    if private is None: private=False
    if topic is None: topic=""
    if private is True and role=="member": fail(403,"forbidden")
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name) or not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,"invalid channel")
    with tx() as c:
        try:
            c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(w["id"],name,int(private),0,topic,0,uid,now()))
            cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,now()))
        except Exception as e:
            if "UNIQUE" in str(e): fail(409,"channel already exists")
            raise
    return json_response({"channel":channel_obj(get_channel(cid))},201)
@routes.post("/api/channels/{id}/join")
async def join(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); not_archived(c); uid=request["user"]["id"]
    if c["is_dm"]:
        if not is_ch_member(uid,cid): fail(403,"forbidden")
        return json_response({"channel":channel_obj(c)})
    w=db().execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone(); role=role_of(uid,w["id"])
    if c["is_private"] and not is_ch_member(uid,c["id"]): fail(403,"forbidden")
    if role=="guest": fail(403,"forbidden")
    with tx() as x:
        if not role:
            if w["join_mode"]!="open": fail(403,"forbidden")
            x.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
        if not is_ch_member(uid,c["id"]):
            x.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(c["id"],uid,now()))
            emit(x,c["id"],"member.joined",{"user_id":uid,"user":user_obj(user_by_id(uid))})
    return json_response({"channel":channel_obj(get_channel(c["id"]))})
@routes.patch("/api/channels/{id}")
async def patch_channel(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); not_archived(c); uid=request["user"]["id"]
    w=db().execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if not is_ch_member(uid,cid) and w["owner_id"]!=uid: fail(403,"forbidden")
    b=parse_body(request); topic=b.get("topic",c["topic"])
    if topic is None or not isinstance(topic,str) or len(topic)>250: fail(400,"invalid topic")
    with tx() as x:
        x.execute("UPDATE channels SET topic=? WHERE id=?",(topic,cid))
        updated=channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone())
        emit(x,cid,"channel.updated",{"channel":updated})
    return json_response({"channel":channel_obj(get_channel(cid))})
@routes.post("/api/channels/{id}/leave")
async def leave(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); uid=request["user"]["id"]
    if not can_reach(c,uid): fail(404,"channel not found")
    with tx() as x:
        removed=x.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid))
        if removed.rowcount:
            emit(x,cid,"member.left",{"user_id":uid,"user":user_obj(user_by_id(uid))})
    return json_response({"channel":channel_obj(c)})
@routes.get("/api/channels/{id}/members")
async def channel_members(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); need_access(request["user"]["id"],cid)
    rows=db().execute("SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id",(cid,))
    return json_response({"members":[user_obj(x) for x in rows]})
@routes.post("/api/channels/{id}/archive")
async def archive(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); w=db().execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if w["owner_id"]!=request["user"]["id"]: fail(403,"forbidden")
    with tx() as x:
        changed=x.execute("UPDATE channels SET is_archived=1 WHERE id=? AND is_archived=0",(cid,))
        if changed.rowcount:
            emit(x,cid,"channel.archived",{"channel":channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone())})
    return json_response({"channel":channel_obj(get_channel(cid))})
@routes.post("/api/channels/{id}/unarchive")
async def unarchive(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); w=db().execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if w["owner_id"]!=request["user"]["id"]: fail(403,"forbidden")
    with tx() as x:
        changed=x.execute("UPDATE channels SET is_archived=0 WHERE id=? AND is_archived=1",(cid,))
        if changed.rowcount:
            emit(x,cid,"channel.unarchived",{"channel":channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone())})
    return json_response({"channel":channel_obj(get_channel(cid))})
@routes.get("/api/channels/{id}/read")
async def get_read(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    get_channel(cid); need_access(request["user"]["id"],cid)
    return json_response({"read_state":read_state(request["user"]["id"],cid)})
@routes.post("/api/channels/{id}/read")
async def post_read(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    get_channel(cid); need_access(request["user"]["id"],cid); b=parse_body(request); n=b.get("last_read_event_id")
    if not is_int(n) or n<0: fail(400,"invalid read state")
    uid=request["user"]["id"]; old=db().execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone()
    if not old:
        with tx() as x: x.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?)",(uid,cid,n))
    elif n>old["last_read_event_id"]:
        with tx() as x: x.execute("UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?",(n,uid,cid))
    return json_response({"read_state":read_state(uid,cid)})

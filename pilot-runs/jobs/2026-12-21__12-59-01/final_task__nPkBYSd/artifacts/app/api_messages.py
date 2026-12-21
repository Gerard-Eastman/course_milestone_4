from aiohttp import web
from core import _CONN, tx, now, parse_body, fail, as_id, get_channel, get_ws, role_of, is_ch_member, channel_obj, can_access, need_access, not_archived, message_obj, emit, enc_cursor, dec_cursor, user_obj
routes=web.RouteTableDef()

def limit_arg(request):
    raw=request.query.get("limit")
    if raw in (None,""): return 50
    if not isinstance(raw,str) or not raw.isdigit() or not 1<=int(raw)<=200: fail(400,"invalid limit")
    return int(raw)

def msg_or_404(mid):
    if mid is None: fail(404,"message not found")
    r=_CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: fail(404,"message not found")
    return r

def command_of(raw):
    if not isinstance(raw,str) or not raw.startswith("/") or raw.startswith("//"):
        return (None,None)
    rest=raw[1:]
    if not rest or rest[0].isspace():
        fail(400,"unknown command")
    command=rest.split(None,1)[0]
    text=rest[len(command):].strip() if command else ""
    if command not in ("me","shrug","topic","invite","archive","unarchive"):
        fail(400,"unknown command")
    return command,text

def _add_channel_member(db,cid,uid):
    if _CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone():
        return False
    db.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,now()))
    return True

def side_effect_command(c,cid,uid,command,text):
    w=_CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if command=="topic":
        if not (is_ch_member(uid,cid) or (w and w["owner_id"]==uid)): fail(403,"forbidden")
        if len(text)>250: fail(400,"invalid topic")
        with tx() as db:
            db.execute("UPDATE channels SET topic=? WHERE id=?",(text,cid))
            emit(db,cid,"channel.updated",{"channel":channel_obj(get_channel(cid))})
        return {"message":None,"channel":channel_obj(get_channel(cid))}
    if command=="invite":
        import re
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): fail(400,"invalid invite")
        username=text[1:]
        u=_CONN.execute("SELECT * FROM users WHERE username=?",(username,)).fetchone()
        if not u or not w or not role_of(u["id"],w["id"]): fail(400,"invalid invite")
        with tx() as db:
            added=_add_channel_member(db,cid,u["id"])
            if added:
                emit(db,cid,"member.joined",{"user_id":u["id"],"user":user_obj(u)})
        return {"message":None,"channel":channel_obj(get_channel(cid)),"invited_user":user_obj(u)}
    if command in ("archive","unarchive"):
        if not w or w["owner_id"]!=uid: fail(403,"forbidden")
        value=command=="archive"
        with tx() as db:
            if bool(c["is_archived"])!=value:
                db.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),cid))
                emit(db,cid,"channel.archived" if value else "channel.unarchived",{"channel":channel_obj(get_channel(cid))})
        return {"message":None,"channel":channel_obj(get_channel(cid))}
    return None

@routes.post("/api/channels/{id}/messages")
async def post_message(request):
    cid=as_id(request.match_info["id"]); c=get_channel(cid); uid=request["user"]["id"]
    b=await parse_body(request); body=b.get("body")
    command=None
    if isinstance(body,str):
        command,_=command_of(body)
    if c["is_archived"] and command!="unarchive": not_archived(c)
    need_access(uid,cid)
    if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
    command,text=command_of(body)
    if command in ("topic","invite","archive","unarchive"):
        return web.json_response(side_effect_command(c,cid,uid,command,text),status=201)
    if command=="me" and not text: fail(400,"invalid command")
    if command=="shrug":
        body=text+" ¯\\_(ツ)_/¯" if text else "¯\\_(ツ)_/¯"
    parent=b.get("parent_id")
    if parent is not None:
        parent=as_id(parent)
        if parent is None: fail(400,"invalid parent")
        pr=msg_or_404(parent)
        if pr["deleted"]: fail(404,"parent not found")
        if pr["channel_id"]!=cid: fail(400,"parent channel mismatch")
    files=b.get("file_ids")
    if files is None: files=[]
    if not isinstance(files,list): fail(400,"invalid files")
    file_rows=[]
    if files:
        if len({as_id(x) for x in files}) != len(files) or any(as_id(x) is None for x in files): fail(400,"invalid files")
        for x in files:
            fr=_CONN.execute("SELECT * FROM files WHERE id=?",(as_id(x),)).fetchone()
            if not fr or fr["uploader_id"]!=uid or fr["message_id"] is not None: fail(400,"invalid file")
            file_rows.append(fr)
    t=now()
    with tx() as db:
        db.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)",(cid,uid,body,parent,t))
        mid=db.execute("SELECT last_insert_rowid()").fetchone()[0]
        for pos,fr in enumerate(file_rows): db.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,fr["id"]))
        for mentioned in __import__("core").resolve_mentions(body,cid,uid):
            db.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        row=db.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        kind="message.reply" if parent is not None else "message.created"
        fields={"message":message_obj(row)}
        if parent is not None: fields["parent_id"]=parent
        eid,_=emit(db,cid,kind,fields)
        db.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
    return web.json_response({"message":message_obj(row)},status=201)

@routes.get("/api/channels/{id}/messages")
async def list_messages(request):
    cid=as_id(request.match_info["id"]); c=get_channel(cid); need_access(request["user"]["id"],cid)
    lim=limit_arg(request); cur=dec_cursor(request.query.get("cursor"),"messages")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"
    args=[cid]
    if cur is not None: q+=" AND id<?"; args.append(cur)
    q+=" ORDER BY id DESC LIMIT ?"; args.append(lim+1)
    rows=_CONN.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    nxt=enc_cursor("messages",rows[-1]["id"]) if more and rows else None
    return web.json_response({"messages":[message_obj(r) for r in rows],"next_cursor":nxt})

@routes.get("/api/messages/{id}/replies")
async def list_replies(request):
    mid=as_id(request.match_info["id"]); parent=msg_or_404(mid)
    if parent["deleted"]: fail(404,"message not found")
    c=get_channel(parent["channel_id"]); need_access(request["user"]["id"],c["id"])
    lim=limit_arg(request); cur=dec_cursor(request.query.get("cursor"),"replies")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id=? AND deleted=0"; args=[c["id"],mid]
    if cur is not None: q+=" AND id>?"; args.append(cur)
    q+=" ORDER BY id ASC LIMIT ?"; args.append(lim+1)
    rows=_CONN.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    nxt=enc_cursor("replies",rows[-1]["id"]) if more and rows else None
    return web.json_response({"replies":[message_obj(r) for r in rows],"next_cursor":nxt})

@routes.patch("/api/messages/{id}")
async def edit_message(request):
    mid=as_id(request.match_info["id"]); row=msg_or_404(mid); c=get_channel(row["channel_id"]); not_archived(c)
    uid=request["user"]["id"]
    if row["author_id"]!=uid: fail(403,"forbidden")
    if row["deleted"]: fail(409,"deleted")
    b=await parse_body(request); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
    t=now()
    with tx() as db:
        db.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,t,mid))
        db.execute("DELETE FROM mentions WHERE message_id=?",(mid,))
        for mentioned in __import__("core").resolve_mentions(body,c["id"],uid):
            db.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        nr=db.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        emit(db,c["id"],"message.updated",{"message":message_obj(nr)})
    return web.json_response({"message":message_obj(nr)})

@routes.delete("/api/messages/{id}")
async def delete_message(request):
    mid=as_id(request.match_info["id"]); row=msg_or_404(mid); c=get_channel(row["channel_id"]); not_archived(c)
    uid=request["user"]["id"]; w=get_ws_for_channel(c)
    if row["deleted"]: return web.json_response({"deleted":True})
    if row["author_id"]!=uid and w["owner_id"]!=uid: fail(403,"forbidden")
    with tx() as db:
        db.execute("UPDATE messages SET deleted=1 WHERE id=?",(mid,))
        eid,_=emit(db,c["id"],"message.deleted",{"message_id":mid,"parent_id":row["parent_id"],"message":{"id":mid,"channel_id":c["id"],"parent_id":row["parent_id"]}})
        db.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
    return web.json_response({"deleted":True})

def get_ws_for_channel(c):
    return _CONN.execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()

@routes.post("/api/messages/{id}/reactions")
async def add_reaction(request):
    mid=as_id(request.match_info["id"]); row=msg_or_404(mid)
    if row["deleted"]: fail(404,"message not found")
    c=get_channel(row["channel_id"]); not_archived(c); need_access(request["user"]["id"],c["id"])
    b=await parse_body(request); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: fail(400,"invalid emoji")
    uid=request["user"]["id"]; exists=_CONN.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone()
    if not exists:
        with tx() as db:
            db.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(mid,uid,emoji))
            rs=message_obj(db.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())["reactions"]
            emit(db,c["id"],"reaction.added",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":rs})
    return web.json_response({"reactions":message_obj(_CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())["reactions"]})

@routes.delete("/api/messages/{id}/reactions/{emoji}")
async def remove_reaction(request):
    mid=as_id(request.match_info["id"]); row=msg_or_404(mid)
    if row["deleted"]: fail(404,"message not found")
    c=get_channel(row["channel_id"]); not_archived(c); need_access(request["user"]["id"],c["id"])
    emoji=request.match_info["emoji"]; uid=request["user"]["id"]
    exists=_CONN.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone()
    if exists:
        with tx() as db:
            db.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji))
            rs=message_obj(db.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())["reactions"]
            emit(db,c["id"],"reaction.removed",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":rs})
    return web.json_response({"reactions":message_obj(_CONN.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())["reactions"]})

@routes.get("/api/search")
async def search(request):
    q=request.query.get("q","").strip()
    if not q: fail(400,"missing query")
    lim=limit_arg(request); cur=dec_cursor(request.query.get("cursor"),"search")
    wid=request.query.get("workspace_id")
    if wid is not None:
        if not wid.isdigit(): fail(400,"invalid workspace")
        if not _CONN.execute("SELECT 1 FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE w.id=? AND m.user_id=?",(int(wid),request["user"]["id"])).fetchone():
            return web.json_response({"results":[],"next_cursor":None})
    rows=[]
    for r in _CONN.execute("SELECT * FROM messages WHERE deleted=0 ORDER BY id DESC").fetchall():
        if cur is not None and r["id"]>=cur: continue
        c=_CONN.execute("SELECT * FROM channels WHERE id=?",(r["channel_id"],)).fetchone()
        if wid is not None and c["workspace_id"]!=int(wid): continue
        if not can_access(request["user"]["id"],c["id"]): continue
        if q.casefold() in r["body"].casefold(): rows.append(r)
        if len(rows)>=lim+1: break
    more=len(rows)>lim; rows=rows[:lim]
    return web.json_response({"results":[message_obj(r) for r in rows],"next_cursor":enc_cursor("search",rows[-1]["id"]) if more and rows else None})

@routes.post("/api/messages/{id}/pin")
async def pin(request):
    mid=as_id(request.match_info["id"]); row=msg_or_404(mid)
    if row["deleted"]: fail(404,"message not found")
    c=get_channel(row["channel_id"]); not_archived(c); need_access(request["user"]["id"],c["id"])
    old=_CONN.execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    if old: return web.json_response({"pin":{"message_id":old["message_id"],"pinned_by":old["pinned_by"],"pinned_at":old["pinned_at"]}})
    t=now()
    with tx() as db: db.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(mid,c["id"],request["user"]["id"],t))
    return web.json_response({"pin":{"message_id":mid,"pinned_by":request["user"]["id"],"pinned_at":t}})

@routes.delete("/api/messages/{id}/pin")
async def unpin(request):
    mid=as_id(request.match_info["id"]); row=msg_or_404(mid)
    if row["deleted"]: fail(404,"message not found")
    c=get_channel(row["channel_id"]); not_archived(c); need_access(request["user"]["id"],c["id"])
    with tx() as db: db.execute("DELETE FROM pins WHERE message_id=?",(mid,))
    return web.json_response({"unpinned":True})

@routes.get("/api/channels/{id}/pins")
async def list_pins(request):
    cid=as_id(request.match_info["id"]); c=get_channel(cid); need_access(request["user"]["id"],cid)
    lim=limit_arg(request); cur=dec_cursor(request.query.get("cursor"),"pins")
    q="SELECT * FROM pins WHERE channel_id=?"; args=[cid]
    if cur is not None: q+=" AND id<?"; args.append(cur)
    q+=" ORDER BY id DESC LIMIT ?"; args.append(lim+1)
    rows=_CONN.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    out=[]
    for p in rows:
        m=_CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(p["message_id"],)).fetchone()
        if m: out.append({"message":message_obj(m),"message_id":p["message_id"],"pinned_by":p["pinned_by"],"pinned_at":p["pinned_at"]})
    return web.json_response({"pins":out,"next_cursor":enc_cursor("pins",rows[-1]["id"]) if more and rows else None})

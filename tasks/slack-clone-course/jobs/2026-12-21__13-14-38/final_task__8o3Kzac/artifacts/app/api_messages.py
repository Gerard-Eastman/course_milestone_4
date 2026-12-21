from aiohttp import web
import core

routes = web.RouteTableDef()

def limit_arg(request):
    v=request.query.get("limit")
    if v in (None,""): return 50
    if not isinstance(v,str) or not v.isdigit() or not 1 <= int(v) <= 200:
        core.fail(400,"invalid limit")
    return int(v)

def msg_row(mid):
    return core.db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()

def active_message(mid):
    r=msg_row(mid)
    if not r or r["deleted"]: core.fail(404,"message not found")
    return r

def reactions(mid):
    rows=core.db().execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)).fetchall()
    out=[]
    for r in rows:
        x=next((z for z in out if z["emoji"]==r["emoji"]),None)
        if x is None:
            x={"emoji":r["emoji"],"count":0,"user_ids":[]}; out.append(x)
        x["count"]+=1; x["user_ids"].append(int(r["user_id"]))
    return out

@routes.post("/api/channels/{id}/messages")
async def post_message(request):
    cid=core.as_id(request.match_info["id"]); ch=core.get_channel(cid); core.not_archived(ch)
    uid=request["user"]["id"]; core.need_access(uid,cid); b=await core.parse_body(request)
    body=b.get("body")
    if not isinstance(body,str) or not body.strip(): core.fail(400,"invalid body")
    if body.startswith("/") and not body.startswith("//"):
        if body.startswith("/topic "):
            topic=body[7:].strip()
            if not topic or len(topic)>250: core.fail(400,"invalid topic")
            with core.tx() as c:
                c.execute("UPDATE channels SET topic=? WHERE id=?",(topic,cid))
            return web.json_response({"message":None,"channel":core.channel_obj(core.get_channel(cid))},status=201)
        if body.startswith("/archive") or body.startswith("/unarchive"):
            ws=core.db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
            if ws["owner_id"]!=uid: core.fail(403,"forbidden")
            value=0 if body.startswith("/unarchive") else 1
            with core.tx() as c: c.execute("UPDATE channels SET is_archived=? WHERE id=?",(value,cid))
            return web.json_response({"message":None,"channel":core.channel_obj(core.get_channel(cid))},status=201)
        if body.startswith("/invite "):
            target=body[8:].strip()
            if target.startswith("@"): target=target[1:]
            u=core.db().execute("SELECT * FROM users WHERE username=?",(target,)).fetchone()
            if not u: core.fail(404,"user not found")
            ws=core.db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
            if core.role_of(uid,ws["id"]) not in ("owner","admin"): core.fail(403,"forbidden")
            if not core.role_of(u["id"],ws["id"]):
                with core.tx() as c:
                    c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(ws["id"],u["id"],"member",core.now()))
            return web.json_response({"message":None,"invited_user":core.user_obj(u)},status=201)
        if body.startswith("/shrug"):
            body=(body[6:].strip()+" ¯\\_(ツ)_/¯").strip()
        elif body.startswith("/me "):
            pass
        elif body == "/me" or body.startswith("/unknown") or (body.startswith("/") and not body.startswith(("/me ","/shrug","/topic ","/invite ","/archive","/unarchive"))):
            core.fail(400,"unknown command")
    file_ids=b.get("file_ids")
    if file_ids is not None and not isinstance(file_ids,list): core.fail(400,"invalid file")
    if file_ids:
        if len(set(file_ids)) != len(file_ids): core.fail(400,"invalid file")
        for fid in file_ids:
            if not core.as_id(fid): core.fail(400,"invalid file")
            fr=core.db().execute("SELECT * FROM files WHERE id=?",(core.as_id(fid),)).fetchone()
            if not fr or fr["uploader_id"]!=uid or fr["message_id"] is not None: core.fail(400,"invalid file")
    parent=b.get("parent_id")
    if parent is not None:
        pid=core.as_id(parent)
        if pid is None: core.fail(400,"invalid parent")
        pr=msg_row(pid)
        if not pr or pr["deleted"]: core.fail(404,"parent not found")
        if pr["channel_id"]!=cid: core.fail(400,"parent channel mismatch")
        parent=pid
    with core.tx() as c:
        t=core.now()
        cur=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)",(cid,uid,body,parent,t))
        mid=cur.lastrowid
        kind="message.reply" if parent is not None else "message.created"
        if file_ids:
            for pos,fid in enumerate(file_ids):
                c.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,core.as_id(fid)))
        core.resolve_mentions(c,mid,body,uid,ch["workspace_id"])
        m=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        event_message=core.message_obj(m,c)
        event_fields={"message":event_message}
        if parent is not None: event_fields["parent_id"]=parent
        if file_ids: event_fields["files"]=event_message.get("files",[])
        eid,payload=core.emit(c,cid,kind,event_fields)
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
        m=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    return web.json_response({"message":core.message_obj(m)},status=201)

@routes.get("/api/channels/{id}/messages")
async def list_messages(request):
    cid=core.as_id(request.match_info["id"]); ch=core.get_channel(cid); core.need_access(request["user"]["id"],cid)
    n=limit_arg(request); cur=core.dec_cursor(request.query.get("cursor"),"messages")
    sql="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"
    args=[cid]
    if cur is not None: sql+=" AND id<?"; args.append(cur)
    sql+=" ORDER BY id DESC LIMIT ?"; args.append(n+1)
    rows=core.db().execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({"messages":[core.message_obj(r) for r in rows],"next_cursor":core.enc_cursor("messages",rows[-1]["id"]) if more else None})

@routes.get("/api/messages/{id}/replies")
async def list_replies(request):
    pid=core.as_id(request.match_info["id"]); parent=active_message(pid)
    core.need_access(request["user"]["id"],parent["channel_id"]); n=limit_arg(request); cur=core.dec_cursor(request.query.get("cursor"),"replies")
    sql="SELECT * FROM messages WHERE parent_id=? AND deleted=0"; args=[pid]
    if cur is not None: sql+=" AND id>?"; args.append(cur)
    sql+=" ORDER BY id ASC LIMIT ?"; args.append(n+1)
    rows=core.db().execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({"replies":[core.message_obj(r) for r in rows],"next_cursor":core.enc_cursor("replies",rows[-1]["id"]) if more else None})

@routes.patch("/api/messages/{id}")
async def edit_message(request):
    mid=core.as_id(request.match_info["id"]); raw=msg_row(mid)
    if not raw: core.fail(404,"message not found")
    if raw["deleted"]: core.fail(409,"message deleted")
    m=raw; ch=core.get_channel(m["channel_id"]); core.not_archived(ch)
    if request["user"]["id"]!=m["author_id"]: core.fail(403,"forbidden")
    b=await core.parse_body(request); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): core.fail(400,"invalid body")
    t=core.now()
    with core.tx() as c:
        c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,t,mid))
        c.execute("DELETE FROM mentions WHERE message_id=?",(mid,))
        core.resolve_mentions(c,mid,body,m["author_id"],ch["workspace_id"])
        m=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        core.emit(c,m["channel_id"],"message.updated",{"message":core.message_obj(m)})
    return web.json_response({"message":core.message_obj(m)})

@routes.delete("/api/messages/{id}")
async def delete_message(request):
    mid=core.as_id(request.match_info["id"]); m=msg_row(mid)
    if not m: core.fail(404,"message not found")
    ch=core.get_channel(m["channel_id"]); core.not_archived(ch)
    ws=core.db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if request["user"]["id"] not in (m["author_id"],ws["owner_id"]): core.fail(403,"forbidden")
    if m["deleted"]:
        return web.json_response({"deleted":True})
    with core.tx() as c:
        c.execute("UPDATE messages SET deleted=1 WHERE id=?",(mid,))
        core.emit(c,m["channel_id"],"message.deleted",{"message_id":mid,"parent_id":m["parent_id"],"message":{"id":mid,"channel_id":m["channel_id"],"parent_id":m["parent_id"]}})
    return web.json_response({"deleted":True})

@routes.post("/api/messages/{id}/reactions")
async def add_reaction(request):
    mid=core.as_id(request.match_info["id"]); m=active_message(mid); ch=core.get_channel(m["channel_id"]); core.not_archived(ch); core.need_access(request["user"]["id"],ch["id"])
    b=await core.parse_body(request); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: core.fail(400,"invalid emoji")
    uid=request["user"]["id"]; c=core.db()
    exists=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone()
    if not exists:
        with core.tx() as tx:
            tx.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(mid,uid,emoji))
            rs=[]
            for rr in tx.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)):
                z=next((x for x in rs if x["emoji"]==rr["emoji"]),None)
                if z is None: z={"emoji":rr["emoji"],"count":0,"user_ids":[]}; rs.append(z)
                z["user_ids"].append(int(rr["user_id"])); z["count"]=len(z["user_ids"])
            core.emit(tx,m["channel_id"],"reaction.added",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":rs})
    return web.json_response({"reactions":reactions(mid)})

@routes.delete("/api/messages/{id}/reactions/{emoji}")
async def remove_reaction(request):
    mid=core.as_id(request.match_info["id"]); m=active_message(mid); ch=core.get_channel(m["channel_id"]); core.not_archived(ch); core.need_access(request["user"]["id"],ch["id"])
    emoji=request.match_info["emoji"]; uid=request["user"]["id"]
    if core.db().execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone():
        with core.tx() as tx:
            tx.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji))
            rs=[]
            for rr in tx.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)):
                z=next((x for x in rs if x["emoji"]==rr["emoji"]),None)
                if z is None: z={"emoji":rr["emoji"],"count":0,"user_ids":[]}; rs.append(z)
                z["user_ids"].append(int(rr["user_id"])); z["count"]=len(z["user_ids"])
            core.emit(tx,m["channel_id"],"reaction.removed",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":rs})
    return web.json_response({"reactions":reactions(mid)})

@routes.get("/api/search")
async def search(request):
    q=request.query.get("q")
    if not isinstance(q,str) or not q.strip(): core.fail(400,"invalid query")
    wid=request.query.get("workspace_id")
    if wid is not None:
        if not wid.isdigit(): core.fail(400,"invalid workspace_id")
        wid=int(wid)
        if not core.db().execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wid,request["user"]["id"])).fetchone():
            return web.json_response({"results":[],"next_cursor":None})
    n=limit_arg(request); cur=core.dec_cursor(request.query.get("cursor"),"search")
    term=q.strip().lower().replace("!","!!").replace("%","!%").replace("_","!_")
    rows=core.db().execute('SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE ? ESCAPE "!" ORDER BY m.id DESC', (f"%{term}%",)).fetchall()
    rows=[r for r in rows if core.can_access(request["user"]["id"],r["channel_id"]) and (wid is None or r["channel_id"] in [x["id"] for x in core.db().execute("SELECT id FROM channels WHERE workspace_id=?",(wid,)).fetchall()])]
    if cur is not None: rows=[r for r in rows if r["id"]<cur]
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({"results":[core.message_obj(r) for r in rows],"next_cursor":core.enc_cursor("search",rows[-1]["id"]) if more else None})

@routes.post("/api/messages/{id}/pin")
async def pin(request):
    mid=core.as_id(request.match_info["id"]); m=active_message(mid); ch=core.get_channel(m["channel_id"]); core.not_archived(ch); core.need_access(request["user"]["id"],m["channel_id"])
    row=core.db().execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    if not row:
        with core.tx() as c:
            c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(mid,m["channel_id"],request["user"]["id"],core.now()))
            row=c.execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    return web.json_response({"pin":{"message_id":row["message_id"],"pinned_by":row["pinned_by"],"pinned_at":row["pinned_at"]}})

@routes.delete("/api/messages/{id}/pin")
async def unpin(request):
    mid=core.as_id(request.match_info["id"]); m=active_message(mid); ch=core.get_channel(m["channel_id"]); core.not_archived(ch); core.need_access(request["user"]["id"],m["channel_id"])
    with core.tx() as c: c.execute("DELETE FROM pins WHERE message_id=?",(mid,))
    return web.json_response({"unpinned":True})

@routes.get("/api/channels/{id}/pins")
async def list_pins(request):
    cid=core.as_id(request.match_info["id"]); ch=core.get_channel(cid); core.need_access(request["user"]["id"],cid)
    n=limit_arg(request); cur=core.dec_cursor(request.query.get("cursor"),"pins")
    sql="SELECT m.*,p.id AS pin_row_id,p.message_id AS pin_message_id,p.pinned_by AS pin_pinned_by,p.pinned_at AS pin_pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0"; args=[cid]
    if cur is not None: sql+=" AND p.id<?"; args.append(cur)
    sql+=" ORDER BY p.id DESC LIMIT ?"; args.append(n+1)
    rows=core.db().execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for r in rows:
        out.append({"message":core.message_obj(r),"message_id":r["pin_message_id"],"pinned_by":r["pin_pinned_by"],"pinned_at":r["pin_pinned_at"]})
    return web.json_response({"pins":out,"next_cursor":core.enc_cursor("pins",rows[-1]["pin_row_id"]) if more else None})

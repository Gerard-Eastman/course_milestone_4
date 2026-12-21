from aiohttp import web
import core, json
routes=web.RouteTableDef()
def getm(c,i):
    r=c.execute("SELECT * FROM messages WHERE id=?",(i,)).fetchone()
    if not r: core.fail(404,"message not found")
    return r
def getc(c,i):
    r=c.execute("SELECT * FROM channels WHERE id=?",(i,)).fetchone()
    if not r: core.fail(404,"channel not found")
    return r
def access(c,q,uid):
    if not core.can_access(c,q,uid): core.fail(403,"forbidden")
def lim(req):
    x=req.query.get("limit")
    if x in (None,""): return 50
    if not x.isdigit() or not 1<=int(x)<=200: core.fail(400,"invalid limit")
    return int(x)
def mo(c,r): return core.message_obj(c,r)
def command_of(body):
    if not isinstance(body,str) or not body.startswith("/") or body.startswith("//"): return (None,None)
    tail=body[1:]
    if not tail or tail[0].isspace(): return ("", "")
    parts=tail.split(None,1); cmd=parts[0] if parts else ""
    text=parts[1].strip() if len(parts)>1 else ""
    return cmd,text
@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post(req):
    c=core.db(); q=getc(c,int(req.match_info["id"]))
    try:
        b=await core.parse_body(req)
    except core.Failure:
        if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
        raise
    body=b.get("body")
    command,text=command_of(body)
    if q["is_archived"] and command != "unarchive":
        c.close(); core.fail(423,"channel is archived")
    if not (q["is_archived"] and command=="unarchive"):
        access(c,q,req["user"]["id"])
    if not isinstance(body,str) or not body.strip(): c.close(); core.fail(400,"invalid body")
    if command is not None:
        if command=="me":
            if not text: c.close(); core.fail(400,"invalid command")
        elif command=="shrug":
            body=text+" ¯\\_(ツ)_/¯" if text else "¯\\_(ツ)_/¯"
        elif command=="topic":
            if len(text)>250: c.close(); core.fail(400,"invalid topic")
            w=c.execute("SELECT * FROM workspaces WHERE id=?",(q["workspace_id"],)).fetchone()
            role=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(q["workspace_id"],req["user"]["id"])).fetchone()
            if not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(q["id"],req["user"]["id"])).fetchone() and not (role and role["role"]=="owner"):
                c.close(); core.fail(403,"forbidden")
            with core.tx(c):
                c.execute("UPDATE channels SET topic=? WHERE id=?",(text,q["id"])); q=getc(c,q["id"])
                core.emit(c,q["id"],"channel.updated",{"channel":core.channel_obj(q)})
            c.close(); return web.json_response({"message":None,"channel":core.channel_obj(q)},status=201)
        elif command=="invite":
            import re
            if not re.fullmatch(r"@[A-Za-z0-9_]+",text): c.close(); core.fail(400,"invalid invite")
            u=c.execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
            if not u or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(q["workspace_id"],u["id"])).fetchone():
                c.close(); core.fail(400,"invalid invite")
            if not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(q["id"],u["id"])).fetchone():
                with core.tx(c):
                    c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(q["id"],u["id"],core.now()))
                    core.emit(c,q["id"],"member.joined",{"user_id":int(u["id"]),"user":core.user_obj(u)})
            q=getc(c,q["id"]); c.close()
            return web.json_response({"message":None,"invited_user":core.user_obj(u),"channel":core.channel_obj(q)},status=201)
        elif command in ("archive","unarchive"):
            role=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(q["workspace_id"],req["user"]["id"])).fetchone()
            if not role or role["role"]!="owner": c.close(); core.fail(403,"forbidden")
            want=command=="archive"; changed=bool(q["is_archived"])!=want
            with core.tx(c):
                if changed:
                    c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(want),q["id"])); q=getc(c,q["id"])
                    core.emit(c,q["id"],"channel.archived" if want else "channel.unarchived",{"channel":core.channel_obj(q)})
            c.close(); return web.json_response({"message":None,"channel":core.channel_obj(q)},status=201)
        else:
            c.close(); core.fail(400,"unknown command")
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    file_ids=b.get("file_ids")
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list) or len({core.as_id(x) for x in file_ids})!=len(file_ids) or any(core.as_id(x) is None for x in file_ids):
        c.close(); core.fail(400,"invalid file")
    file_ids=[core.as_id(x) for x in file_ids]
    for fid in file_ids:
        fr=c.execute("SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL",(fid,req["user"]["id"])).fetchone()
        if not fr: c.close(); core.fail(400,"invalid file")
    pid=b.get("parent_id")
    if pid is not None:
        pid=core.as_id(pid)
        if pid is None: c.close(); core.fail(400,"invalid parent")
        p=getm(c,pid)
        if p["deleted"]: c.close(); core.fail(404,"parent not found")
        if p["channel_id"]!=q["id"]: c.close(); core.fail(400,"parent channel mismatch")
    with core.tx(c):
        t=core.now(); c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(q["id"],req["user"]["id"],body,pid,t)); mid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        r=getm(c,mid)
        for mention_id in core.resolve_mentions(c,body,req["user"]["id"],q["workspace_id"],q["id"]):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_id))
        if file_ids:
            for pos,fid in enumerate(file_ids): c.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,fid))
        r=getm(c,mid); mm=mo(c,r); kind="message.reply" if pid else "message.created"; fields={"message":mm}
        if pid: fields["parent_id"]=pid
        eid,frame=core.emit(c,q["id"],kind,fields); c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid)); r=getm(c,mid); mm=mo(c,r)
    c.close(); return web.json_response({"message":mm},status=201)
@routes.get("/api/channels/{id:[0-9]+}/messages")
async def messages(req):
    c=core.db(); q=getc(c,int(req.match_info["id"])); access(c,q,req["user"]["id"]); n=lim(req); cur=core.dec_cursor(req.query.get("cursor"),"messages")
    sql="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"; args=[q["id"]]
    if cur is not None: sql+=" AND id<?"; args.append(cur)
    rows=c.execute(sql+" ORDER BY id DESC LIMIT ?",args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out={"messages":[mo(c,r) for r in rows],"next_cursor":core.enc_cursor("messages",rows[-1]["id"]) if more else None}; c.close(); return web.json_response(out)
@routes.get("/api/messages/{id:[0-9]+}/replies")
async def replies(req):
    c=core.db(); parent=getm(c,int(req.match_info["id"])); q=getc(c,parent["channel_id"]); access(c,q,req["user"]["id"])
    if parent["deleted"]: c.close(); core.fail(404,"message not found")
    n=lim(req); cur=core.dec_cursor(req.query.get("cursor"),"replies"); sql="SELECT * FROM messages WHERE parent_id=? AND deleted=0"; args=[parent["id"]]
    if cur is not None: sql+=" AND id>?"; args.append(cur)
    rows=c.execute(sql+" ORDER BY id ASC LIMIT ?",args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out={"replies":[mo(c,r) for r in rows],"next_cursor":core.enc_cursor("replies",rows[-1]["id"]) if more else None}; c.close(); return web.json_response(out)
@routes.patch("/api/messages/{id:[0-9]+}")
async def edit(req):
    c=core.db(); r=getm(c,int(req.match_info["id"])); q=getc(c,r["channel_id"])
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    access(c,q,req["user"]["id"])
    if r["author_id"]!=req["user"]["id"]: c.close(); core.fail(403,"forbidden")
    if r["deleted"]: c.close(); core.fail(409,"message deleted")
    b=await core.parse_body(req); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): c.close(); core.fail(400,"invalid body")
    with core.tx(c):
        c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,core.now(),r["id"]))
        c.execute("DELETE FROM mentions WHERE message_id=?",(r["id"],))
        for mention_id in core.resolve_mentions(c,body,r["author_id"],q["workspace_id"],q["id"]):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(r["id"],mention_id))
        r=getm(c,r["id"]); core.emit(c,q["id"],"message.updated",{"message":mo(c,r)})
    out=mo(c,r); c.close(); return web.json_response({"message":out})
@routes.delete("/api/messages/{id:[0-9]+}")
async def delete(req):
    c=core.db(); r=getm(c,int(req.match_info["id"])); q=getc(c,r["channel_id"])
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    access(c,q,req["user"]["id"]); w=c.execute("SELECT * FROM workspaces WHERE id=?",(q["workspace_id"],)).fetchone(); m=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(w["id"],req["user"]["id"])).fetchone()
    if r["author_id"]!=req["user"]["id"] and not (m and m["role"]=="owner"): c.close(); core.fail(403,"forbidden")
    if not r["deleted"]:
        with core.tx(c):
            c.execute("UPDATE messages SET deleted=1 WHERE id=?",(r["id"],)); core.emit(c,q["id"],"message.deleted",{"message_id":r["id"],"parent_id":r["parent_id"],"message":{"id":r["id"],"channel_id":r["channel_id"],"parent_id":r["parent_id"]}})
    c.close(); return web.json_response({"deleted":True})
@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def addreact(req):
    c=core.db(); r=getm(c,int(req.match_info["id"])); q=getc(c,r["channel_id"])
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    access(c,q,req["user"]["id"])
    if r["deleted"]: c.close(); core.fail(404,"message not found")
    b=await core.parse_body(req); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: c.close(); core.fail(400,"invalid emoji")
    exists=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],req["user"]["id"],emoji)).fetchone()
    with core.tx(c):
        if not exists:
            c.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(r["id"],req["user"]["id"],emoji)); rr=mo(c,getm(c,r["id"])); core.emit(c,q["id"],"reaction.added",{"message_id":r["id"],"emoji":emoji,"user_id":req["user"]["id"],"reactions":rr["reactions"]})
        rr=mo(c,getm(c,r["id"]))["reactions"]
    c.close(); return web.json_response({"reactions":rr})
@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def remover(req):
    c=core.db(); r=getm(c,int(req.match_info["id"])); q=getc(c,r["channel_id"])
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    access(c,q,req["user"]["id"])
    if r["deleted"]: c.close(); core.fail(404,"message not found")
    emoji=req.match_info["emoji"]; exists=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],req["user"]["id"],emoji)).fetchone()
    with core.tx(c):
        if exists:
            c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],req["user"]["id"],emoji)); rr=mo(c,getm(c,r["id"]))["reactions"]; core.emit(c,q["id"],"reaction.removed",{"message_id":r["id"],"emoji":emoji,"user_id":req["user"]["id"],"reactions":rr})
        rr=mo(c,getm(c,r["id"]))["reactions"]
    c.close(); return web.json_response({"reactions":rr})

@routes.get("/api/search")
async def search(req):
    q=req.query.get("q")
    if not isinstance(q,str) or not q.strip(): core.fail(400,"invalid query")
    c=core.db(); uid=req["user"]["id"]; wid=req.query.get("workspace_id")
    if wid is not None:
        wid=core.as_id(wid)
        if wid is None: c.close(); core.fail(400,"invalid workspace_id")
        if not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone():
            c.close(); return web.json_response({"results":[],"next_cursor":None})
    n=lim(req); cur=core.dec_cursor(req.query.get("cursor"),"search")
    rows=c.execute("SELECT m.*,ch.workspace_id FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\'"+(" AND ch.workspace_id=?" if wid else "")+" ORDER BY m.id DESC",(("%"+q.strip().replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%",wid) if wid else ("%"+q.strip().replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%",))).fetchall()
    rows=[r for r in rows if (cur is None or r["id"]<cur) and core.can_access(c,c.execute("SELECT * FROM channels WHERE id=?",(r["channel_id"],)).fetchone(),uid)]
    more=len(rows)>n; rows=rows[:n]; out={"results":[mo(c,r) for r in rows],"next_cursor":core.enc_cursor("search",rows[-1]["id"]) if more else None}; c.close(); return web.json_response(out)

@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin(req):
    c=core.db(); r=getm(c,int(req.match_info["id"])); q=getc(c,r["channel_id"])
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    access(c,q,req["user"]["id"])
    if r["deleted"]: c.close(); core.fail(404,"message not found")
    x=c.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
    if not x:
        with core.tx(c):
            c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(r["id"],q["id"],req["user"]["id"],core.now())); x=c.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
    out={"message_id":int(x["message_id"]),"pinned_by":int(x["pinned_by"]),"pinned_at":x["pinned_at"]}; c.close(); return web.json_response({"pin":out})

@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin(req):
    c=core.db(); r=getm(c,int(req.match_info["id"])); q=getc(c,r["channel_id"])
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    access(c,q,req["user"]["id"])
    if r["deleted"]: c.close(); core.fail(404,"message not found")
    with core.tx(c): c.execute("DELETE FROM pins WHERE message_id=?",(r["id"],))
    c.close(); return web.json_response({"unpinned":True})

@routes.get("/api/channels/{id:[0-9]+}/pins")
async def pins(req):
    c=core.db(); q=getc(c,int(req.match_info["id"])); access(c,q,req["user"]["id"]); n=lim(req); cur=core.dec_cursor(req.query.get("cursor"),"pins")
    sql="SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0"; args=[q["id"]]
    if cur is not None: sql+=" AND p.id<?"; args.append(cur)
    rows=c.execute("SELECT p.id AS pin_row,p.message_id,p.channel_id,p.pinned_by,p.pinned_at,m.id AS mid,m.channel_id AS mch,m.author_id,m.body,m.parent_id,m.event_id,m.created_at,m.edited_at,m.deleted FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0"+(" AND p.id<?" if cur is not None else "")+" ORDER BY p.id DESC LIMIT ?",args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for r in rows:
        mr={"id":r["mid"],"channel_id":r["mch"],"author_id":r["author_id"],"body":r["body"],"parent_id":r["parent_id"],"event_id":r["event_id"],"created_at":r["created_at"],"edited_at":r["edited_at"],"deleted":r["deleted"]}
        out.append({"message":mo(c,mr),"message_id":int(r["message_id"]),"pinned_by":int(r["pinned_by"]),"pinned_at":r["pinned_at"]})
    result={"pins":out,"next_cursor":core.enc_cursor("pins",rows[-1]["pin_row"]) if more else None}; c.close(); return web.json_response(result)

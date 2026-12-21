from aiohttp import web
import re
from core import db, tx, fail, parse_body, now, as_id, get_channel, not_archived, can_access, message_obj, emit, enc_cursor, dec_cursor, role_of

routes=web.RouteTableDef()


def command_of(raw):
    if not isinstance(raw,str) or not raw.startswith("/") or raw.startswith("//"):
        return (None,None)
    tail=raw[1:]
    if not tail or tail.startswith((" ","\t","\n")):
        return ("", "")
    parts=tail.split(None,1)
    return parts[0], (parts[1].strip() if len(parts)>1 else "")

def side_effect_command(c,ch,uid,command,text):
    from core import channel_obj, user_obj
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if command=="topic":
        if not (c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],uid)).fetchone() or w["owner_id"]==uid):
            fail(403,"forbidden")
        if len(text)>250: fail(400,"invalid topic")
        with tx(c):
            c.execute("UPDATE channels SET topic=? WHERE id=?",(text,ch["id"]))
            after=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            emit(c,ch["id"],"channel.updated",{"channel":channel_obj(after)})
        return {"message":None,"channel":channel_obj(after)}
    if command=="invite":
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): fail(400,"invalid invite")
        name=text[1:]
        u=c.execute("SELECT * FROM users WHERE username=?",(name,)).fetchone()
        if not u or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(ch["workspace_id"],u["id"])).fetchone(): fail(400,"invalid invite")
        existed=c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],u["id"])).fetchone()
        with tx(c):
            if not existed:
                c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],u["id"],now()))
                emit(c,ch["id"],"member.joined",{"user_id":int(u["id"]),"user":user_obj(u)})
        return {"message":None,"channel":channel_obj(ch),"invited_user":user_obj(u)}
    if command in ("archive","unarchive"):
        if w["owner_id"]!=uid: fail(403,"forbidden")
        value=command=="archive"
        changed=bool(ch["is_archived"])!=value
        with tx(c):
            c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),ch["id"]))
            after=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            if changed: emit(c,ch["id"],"channel.archived" if value else "channel.unarchived",{"channel":channel_obj(after)})
        return {"message":None,"channel":channel_obj(after)}
    fail(400,"unknown command")

def limit(request):
    x=request.query.get("limit","50")
    if x=="": x="50"
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: fail(400,"invalid limit")
    return int(x)

def msg(c, mid):
    r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r or r["deleted"]: fail(404,"message not found")
    return r

def reactions(c, mid):
    out=[]
    for r in c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)):
        q=next((x for x in out if x["emoji"]==r["emoji"]),None)
        if q is None:
            q={"emoji":r["emoji"],"count":0,"user_ids":[]}; out.append(q)
        q["count"]+=1; q["user_ids"].append(int(r["user_id"]))
    return out

@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post_message(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=get_channel(c,cid)
    b=await parse_body(request); body=b.get("body")
    command,text=command_of(body)
    owner_row=c.execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    is_owner=bool(owner_row and owner_row["owner_id"]==uid)
    if ch["is_archived"]:
        if command=="unarchive" and not is_owner:
            c.close(); fail(403,"forbidden")
        if not (command=="unarchive" and is_owner):
            c.close(); fail(423,"channel is archived")
    if not can_access(c,cid,uid) and not (command=="unarchive" and is_owner):
        c.close(); fail(403,"forbidden")
    if not isinstance(body,str) or not body.strip(): c.close(); fail(400,"invalid body")
    file_ids=b.get("file_ids")
    if file_ids not in (None, []):
        if not isinstance(file_ids,list) or len(set(file_ids)) != len(file_ids):
            c.close(); fail(400,"invalid file")
        checked=[]
        for fid in file_ids:
            x=as_id(fid)
            if x is None:
                c.close(); fail(400,"invalid file")
            fr=c.execute("SELECT * FROM files WHERE id=?",(x,)).fetchone()
            if not fr or fr["uploader_id"]!=uid or fr["message_id"] is not None:
                c.close(); fail(400,"invalid file")
            checked.append(x)
        file_ids=checked
    else: file_ids=[]
    parent=b.get("parent_id")
    if parent is not None:
        pid=as_id(parent)
        if pid is None: c.close(); fail(400,"invalid parent")
        pr=c.execute("SELECT * FROM messages WHERE id=?",(pid,)).fetchone()
        if not pr or pr["deleted"]: c.close(); fail(404,"parent not found")
        if pr["channel_id"]!=cid: c.close(); fail(400,"parent channel mismatch")
        parent=pid
    else: parent=None
    if command is not None:
        if command not in ("me","shrug","topic","invite","archive","unarchive"):
            c.close(); fail(400,"unknown command")
        if command=="me" and not text:
            c.close(); fail(400,"invalid command")
        if command=="shrug":
            body=(text+" " if text else "")+"¯\\_(ツ)_/¯"
        elif command=="me":
            body=body
        elif command in ("topic","invite","archive","unarchive"):
            result=side_effect_command(c,ch,uid,command,text)
            c.close(); return web.json_response(result,status=201)
    t=now()
    with tx(c):
        mid=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)",(cid,uid,body,parent,t)).lastrowid
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        for mentioned in __import__("core").resolve_mentions(c, body, cid, uid):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        for pos,fid in enumerate(file_ids):
            c.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,fid))
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        kind="message.reply" if parent is not None else "message.created"
        eid,_=emit(c,cid,kind,{"message":message_obj(c,r),"parent_id":parent} if parent is not None else {"message":message_obj(c,r)})
        c.execute("UPDATE messages SET event_id=? WHERE id=?", (eid, mid))
    out=message_obj(c,r); c.close()
    return web.json_response({"message":out},status=201)

@routes.get("/api/channels/{id:[0-9]+}/messages")
async def list_messages(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=get_channel(c,cid)
    if not can_access(c,cid,uid): c.close(); fail(403,"forbidden")
    n=limit(request); cur=dec_cursor(request.query.get("cursor"),"messages")
    if cur is None: rows=c.execute("SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 ORDER BY id DESC LIMIT ?",(cid,n+1)).fetchall()
    else: rows=c.execute("SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 AND id<? ORDER BY id DESC LIMIT ?",(cid,cur,n+1)).fetchall()
    more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,r) for r in rows]
    nxt=enc_cursor("messages",rows[-1]["id"]) if more and rows else None
    c.close(); return web.json_response({"messages":out,"next_cursor":nxt})

@routes.get("/api/messages/{id:[0-9]+}/replies")
async def list_replies(request):
    pid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); parent=msg(c,pid)
    if not can_access(c,parent["channel_id"],uid): c.close(); fail(403,"forbidden")
    n=limit(request); cur=dec_cursor(request.query.get("cursor"),"replies")
    if cur is None: rows=c.execute("SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id LIMIT ?",(pid,n+1)).fetchall()
    else: rows=c.execute("SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id LIMIT ?",(pid,cur,n+1)).fetchall()
    more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,r) for r in rows]
    nxt=enc_cursor("replies",rows[-1]["id"]) if more and rows else None
    c.close(); return web.json_response({"replies":out,"next_cursor":nxt})

@routes.patch("/api/messages/{id:[0-9]+}")
async def edit_message(request):
    mid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db()
    r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: c.close(); fail(404,"message not found")
    if r["deleted"]: c.close(); fail(409,"message deleted")
    ch=get_channel(c,r["channel_id"])
    if ch["is_archived"]: c.close(); fail(423,"channel is archived")
    if r["author_id"]!=uid: c.close(); fail(403,"forbidden")
    b=await parse_body(request); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): c.close(); fail(400,"invalid body")
    with tx(c):
        c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,now(),mid))
        c.execute("DELETE FROM mentions WHERE message_id=?",(mid,))
        for mentioned in __import__("core").resolve_mentions(c, body, ch["id"], uid):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        emit(c,ch["id"],"message.updated",{"message":message_obj(c,r)})
    out=message_obj(c,r); c.close(); return web.json_response({"message":out})

@routes.delete("/api/messages/{id:[0-9]+}")
async def delete_message(request):
    mid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db()
    r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: c.close(); fail(404,"message not found")
    ch=get_channel(c,r["channel_id"])
    if ch["is_archived"]: c.close(); fail(423,"channel is archived")
    owner=role_of(c,ch["workspace_id"],uid)=="owner"
    if r["author_id"]!=uid and not owner: c.close(); fail(403,"forbidden")
    if not r["deleted"]:
        with tx(c):
            c.execute("UPDATE messages SET deleted=1 WHERE id=?",(mid,))
            emit(c,ch["id"],"message.deleted",{"message_id":mid,"parent_id":r["parent_id"],"message":{"id":mid,"channel_id":ch["id"],"parent_id":r["parent_id"]}})
    c.close(); return web.json_response({"deleted":True})

@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def add_reaction(request):
    mid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); r=msg(c,mid); ch=get_channel(c,r["channel_id"])
    if ch["is_archived"]: c.close(); fail(423,"channel is archived")
    if not can_access(c,ch["id"],uid): c.close(); fail(403,"forbidden")
    b=await parse_body(request); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: c.close(); fail(400,"invalid emoji")
    existed=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone()
    with tx(c):
        if not existed:
            c.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(mid,uid,emoji))
            emit(c,ch["id"],"reaction.added",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":reactions(c,mid)})
    out=reactions(c,mid); c.close(); return web.json_response({"reactions":out})

@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def remove_reaction(request):
    mid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); r=msg(c,mid); ch=get_channel(c,r["channel_id"])
    if ch["is_archived"]: c.close(); fail(423,"channel is archived")
    if not can_access(c,ch["id"],uid): c.close(); fail(403,"forbidden")
    emoji=request.match_info["emoji"]; existed=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone()
    with tx(c):
        if existed:
            c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji))
            emit(c,ch["id"],"reaction.removed",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":reactions(c,mid)})
    out=reactions(c,mid); c.close(); return web.json_response({"reactions":out})


@routes.get("/api/search")
async def search(request):
    uid=request["user"]["id"]; q=request.query.get("q","").strip()
    if not q: fail(400,"invalid query")
    c=db(); wid=request.query.get("workspace_id")
    if wid is not None and (not wid.isdigit()): c.close(); fail(400,"invalid workspace")
    n=limit(request); cur=dec_cursor(request.query.get("cursor"),"search")
    rows=c.execute("SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\' ORDER BY m.id DESC",("%"+q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%",)).fetchall()
    rows=[r for r in rows if can_access(c,r["channel_id"],uid) and (wid is None or c.execute("SELECT workspace_id FROM channels WHERE id=?",(r["channel_id"],)).fetchone()[0]==int(wid)) and (cur is None or r["id"]<cur)]
    rows=rows[:n+1]; more=len(rows)>n; rows=rows[:n]
    out=[__import__("core").message_obj(c,r) for r in rows]; nxt=enc_cursor("search",rows[-1]["id"]) if more and rows else None
    c.close(); return web.json_response({"results":out,"next_cursor":nxt})

@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin(request):
    mid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); r=msg(c,mid); ch=get_channel(c,r["channel_id"])
    if ch["is_archived"]: c.close(); fail(423,"channel is archived")
    if not can_access(c,ch["id"],uid): c.close(); fail(403,"forbidden")
    old=c.execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    if old: out={"message_id":mid,"pinned_by":int(old["pinned_by"]),"pinned_at":old["pinned_at"]}; c.close(); return web.json_response({"pin":out})
    t=now()
    with tx(c): c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(mid,ch["id"],uid,t))
    c.close(); return web.json_response({"pin":{"message_id":mid,"pinned_by":uid,"pinned_at":t}})

@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin(request):
    mid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); r=msg(c,mid); ch=get_channel(c,r["channel_id"])
    if ch["is_archived"]: c.close(); fail(423,"channel is archived")
    if not can_access(c,ch["id"],uid): c.close(); fail(403,"forbidden")
    with tx(c): c.execute("DELETE FROM pins WHERE message_id=?",(mid,))
    c.close(); return web.json_response({"unpinned":True})

@routes.get("/api/channels/{id:[0-9]+}/pins")
async def list_pins(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; c=db(); ch=get_channel(c,cid)
    if not can_access(c,cid,uid): c.close(); fail(403,"forbidden")
    n=limit(request); cur=dec_cursor(request.query.get("cursor"),"pins")
    sql="SELECT * FROM pins WHERE channel_id=? AND message_id IN (SELECT id FROM messages WHERE deleted=0)"
    args=[cid]
    if cur is not None: sql+=" AND id<?"; args.append(cur)
    sql+=" ORDER BY id DESC LIMIT ?"; args.append(n+1)
    rows=c.execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[{"message":__import__("core").message_obj(c,c.execute("SELECT * FROM messages WHERE id=?",(r["message_id"],)).fetchone()),"message_id":int(r["message_id"]),"pinned_by":int(r["pinned_by"]),"pinned_at":r["pinned_at"]} for r in rows]
    nxt=enc_cursor("pins",rows[-1]["id"]) if more and rows else None
    c.close(); return web.json_response({"pins":out,"next_cursor":nxt})

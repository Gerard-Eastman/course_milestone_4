from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,get_channel,can_access,need_access,not_archived,message_obj,emit,enc_cursor,dec_cursor,user_by_id,resolve_mentions,read_state
routes=web.RouteTableDef()
def limcur(request,kind):
    raw=request.query.get("limit","50")
    if raw=="": raw="50"
    if not isinstance(raw,str) or not raw.isdigit() or not 1<=int(raw)<=200: fail(400,"invalid limit")
    return int(raw),dec_cursor(request.query.get("cursor"),kind)
def msgrow(mid):
    return db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
def reactions(mid):
    out=[]
    for x in db().execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)).fetchall():
        z=next((a for a in out if a["emoji"]==x["emoji"]),None)
        if not z: z={"emoji":x["emoji"],"count":0,"user_ids":[]}; out.append(z)
        z["count"]+=1; z["user_ids"].append(x["user_id"])
    return out
@routes.post("/api/channels/{id}/messages")
async def post_message(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw))
    b=await parse_body(request); body=b.get("body")
    command,text=command_of(body) if isinstance(body,str) else (None,None)
    if ch["is_archived"] and command!="unarchive": not_archived(ch)
    need_access(request["user"]["id"],ch["id"])
    if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
    if command is not None and command not in ("me","shrug","topic","invite","archive","unarchive"): fail(400,"unknown command")
    if command=="me" and not text: fail(400,"empty command")
    if command=="shrug": body=(text+" " if text else "")+"¯\\_(ツ)_/¯"
    if command in ("topic","invite","archive","unarchive"):
        with tx() as c:
            result=await side_effect_command(c,ch,request["user"]["id"],command,text)
        return web.json_response(result,status=201)
    file_ids=b.get("file_ids")
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list): fail(400,"invalid file_ids")
    parsed_files=[]
    if len(set(str(x) for x in file_ids)) != len(file_ids): fail(400,"invalid file_ids")
    for fid in file_ids:
        fid=as_id(fid)
        if fid is None: fail(400,"invalid file_ids")
        f=db().execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
        if not f or f["uploader_id"]!=request["user"]["id"] or f["message_id"] is not None: fail(400,"invalid file_ids")
        parsed_files.append(f["id"])
    parent=b.get("parent_id")
    if parent is not None:
        parent=as_id(parent)
        if parent is None: fail(400,"invalid parent")
        pr=msgrow(parent)
        if not pr or pr["deleted"]: fail(404,"parent not found")
        if pr["channel_id"]!=ch["id"]: fail(400,"parent channel mismatch")
    with tx() as c:
        cur=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(ch["id"],request["user"]["id"],body,parent,now()))
        mid=cur.lastrowid
        for mentioned in resolve_mentions(body,ch["id"],request["user"]["id"]): c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        for pos,fid in enumerate(parsed_files): c.execute("UPDATE files SET message_id=?,pos=? WHERE id=? AND message_id IS NULL",(mid,pos,fid))
        m=msgrow(mid)
        frame=emit(c,ch["id"],"message.reply" if parent is not None else "message.created",{"message":message_obj(m),**({"parent_id":parent} if parent is not None else {})})
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(frame["event_id"],mid))
        m=msgrow(mid)
    return web.json_response({"message":message_obj(m)},status=201)
@routes.get("/api/channels/{id}/messages")
async def list_messages(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); need_access(request["user"]["id"],ch["id"]); n,last=limcur(request,"messages")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"
    args=[ch["id"]]
    if last is not None: q+=" AND id<?"; args.append(last)
    rows=db().execute(q+" ORDER BY id DESC LIMIT ?",args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({"messages":[message_obj(x) for x in rows],"next_cursor":enc_cursor("messages",rows[-1]["id"]) if more and rows else None})
@routes.get("/api/messages/{id}/replies")
async def list_replies(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"message not found")
    parent=msgrow(int(raw))
    if not parent or parent["deleted"]: fail(404,"message not found")
    need_access(request["user"]["id"],parent["channel_id"]); n,last=limcur(request,"replies")
    q="SELECT * FROM messages WHERE parent_id=? AND deleted=0"; args=[parent["id"]]
    if last is not None: q+=" AND id>?"; args.append(last)
    rows=db().execute(q+" ORDER BY id ASC LIMIT ?",args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({"replies":[message_obj(x) for x in rows],"next_cursor":enc_cursor("replies",rows[-1]["id"]) if more and rows else None})
@routes.patch("/api/messages/{id}")
async def edit_message(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"message not found")
    m=msgrow(int(raw))
    if not m: fail(404,"message not found")
    ch=get_channel(m["channel_id"]); not_archived(ch)
    if m["deleted"]: fail(409,"deleted message")
    if m["author_id"]!=request["user"]["id"]: fail(403,"forbidden")
    b=await parse_body(request); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
    with tx() as c:
        c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,now(),m["id"]))
        c.execute("DELETE FROM mentions WHERE message_id=?",(m["id"],))
        for mentioned in resolve_mentions(body,ch["id"],m["author_id"]): c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(m["id"],mentioned))
        emit(c,ch["id"],"message.updated",{"message":message_obj(msgrow(m["id"]))})
    return web.json_response({"message":message_obj(msgrow(m["id"]))})
@routes.delete("/api/messages/{id}")
async def delete_message(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"message not found")
    m=msgrow(int(raw))
    if not m: fail(404,"message not found")
    ch=get_channel(m["channel_id"]); not_archived(ch)
    owner=db().execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()["owner_id"]
    if m["author_id"]!=request["user"]["id"] and owner!=request["user"]["id"]: fail(403,"forbidden")
    if not m["deleted"]:
        with tx() as c:
            c.execute("UPDATE messages SET deleted=1 WHERE id=?",(m["id"],))
            emit(c,ch["id"],"message.deleted",{"message_id":m["id"],"parent_id":m["parent_id"],"message":{"id":m["id"],"channel_id":m["channel_id"],"parent_id":m["parent_id"]}})
    return web.json_response({"deleted":True})
@routes.post("/api/messages/{id}/reactions")
async def add_reaction(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"message not found")
    m=msgrow(int(raw))
    if not m or m["deleted"]: fail(404,"message not found")
    ch=get_channel(m["channel_id"]); not_archived(ch); need_access(request["user"]["id"],ch["id"])
    b=await parse_body(request); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: fail(400,"invalid emoji")
    with tx() as c:
        cur=c.execute("INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(m["id"],request["user"]["id"],emoji))
        if cur.rowcount: emit(c,ch["id"],"reaction.added",{"message_id":m["id"],"emoji":emoji,"user_id":request["user"]["id"],"reactions":reactions(m["id"])})
    return web.json_response({"reactions":reactions(m["id"])})
@routes.delete("/api/messages/{id}/reactions/{emoji}")
async def remove_reaction(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"message not found")
    m=msgrow(int(raw))
    if not m or m["deleted"]: fail(404,"message not found")
    ch=get_channel(m["channel_id"]); not_archived(ch); need_access(request["user"]["id"],ch["id"]); emoji=request.match_info["emoji"]
    with tx() as c:
        cur=c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(m["id"],request["user"]["id"],emoji))
        if cur.rowcount: emit(c,ch["id"],"reaction.removed",{"message_id":m["id"],"emoji":emoji,"user_id":request["user"]["id"],"reactions":reactions(m["id"])})
    return web.json_response({"reactions":reactions(m["id"])})
@routes.get("/api/search")
async def search(request):
    q=request.query.get("q","").strip()
    if not q: fail(400,"query required")
    wid=request.query.get("workspace_id")
    if wid is not None and not wid.isdigit(): fail(400,"invalid workspace_id")
    n,last=limcur(request,"search")
    rows=db().execute("SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ESCAPE '\\' ORDER BY id DESC",("%"+q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%",)).fetchall()
    out=[]
    for r in rows:
        if last is not None and r["id"]>=last: continue
        if wid is not None and r["channel_id"] not in [x["id"] for x in db().execute("SELECT id FROM channels WHERE workspace_id=?",(int(wid),)).fetchall()]: continue
        if can_access(request["user"]["id"],r["channel_id"]): out.append(r)
    more=len(out)>n; out=out[:n]
    return web.json_response({"results":[message_obj(x) for x in out],"next_cursor":enc_cursor("search",out[-1]["id"]) if more and out else None})
@routes.post("/api/messages/{id}/pin")
async def pin(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"message not found")
    m=msgrow(int(raw))
    if not m or m["deleted"]: fail(404,"message not found")
    ch=get_channel(m["channel_id"]); not_archived(ch); need_access(request["user"]["id"],ch["id"])
    old=db().execute("SELECT * FROM pins WHERE message_id=?",(m["id"],)).fetchone()
    if old: p=old
    else:
        with tx() as c:
            c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(m["id"],ch["id"],request["user"]["id"],now()))
        p=db().execute("SELECT * FROM pins WHERE message_id=?",(m["id"],)).fetchone()
    return web.json_response({"pin":{"message_id":p["message_id"],"pinned_by":p["pinned_by"],"pinned_at":p["pinned_at"]}})
@routes.delete("/api/messages/{id}/pin")
async def unpin(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"message not found")
    m=msgrow(int(raw))
    if not m or m["deleted"]: fail(404,"message not found")
    ch=get_channel(m["channel_id"]); not_archived(ch); need_access(request["user"]["id"],ch["id"])
    with tx() as c:c.execute("DELETE FROM pins WHERE message_id=?",(m["id"],))
    return web.json_response({"unpinned":True})
@routes.get("/api/channels/{id}/pins")
async def list_pins(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); need_access(request["user"]["id"],ch["id"]); n,last=limcur(request,"pins")
    q="SELECT p.id AS pin_row_id,p.message_id AS pin_message_id,p.pinned_by AS pin_pinned_by,p.pinned_at AS pin_pinned_at,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0"; args=[ch["id"]]
    if last is not None:q+=" AND p.id<?";args.append(last)
    rows=db().execute(q+" ORDER BY p.id DESC LIMIT ?",args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({"pins":[{"message":message_obj(x),"pinned_by":x["pin_pinned_by"],"pinned_at":x["pin_pinned_at"],"message_id":x["pin_message_id"]} for x in rows],"next_cursor":enc_cursor("pins",rows[-1]["pin_row_id"]) if more and rows else None})
@routes.get("/api/channels/{id}/read")
async def get_read(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); need_access(request["user"]["id"],ch["id"])
    return web.json_response({"read_state":read_state(request["user"]["id"],ch["id"])})
@routes.post("/api/channels/{id}/read")
async def post_read(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"channel not found")
    ch=get_channel(int(raw)); need_access(request["user"]["id"],ch["id"]); b=await parse_body(request); n=b.get("last_read_event_id")
    if not isinstance(n,int) or isinstance(n,bool) or n<0: fail(400,"invalid read state")
    old=db().execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(request["user"]["id"],ch["id"])).fetchone()
    if not old or n>old["last_read_event_id"]:
        with tx() as c:c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(request["user"]["id"],ch["id"],n))
    return web.json_response({"read_state":read_state(request["user"]["id"],ch["id"])})
import re
from core import role_of, is_ch_member, channel_obj, user_obj
def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith("/") or raw.startswith("//"): return (None,None)
        rest=raw[1:]
        if not rest or rest.startswith(" ") or rest.startswith("\t"): return ("/",None)
        parts=rest.split(None,1)
        return parts[0],parts[1].strip() if len(parts)>1 else ""
    except Exception:
        return (None,None)
async def side_effect_command(c,ch,uid,command,text):
    w=db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if command=="topic":
        if uid!=w["owner_id"] and not is_ch_member(uid,ch["id"]): fail(403,"forbidden")
        if len(text)>250: fail(400,"invalid topic")
        c.execute("UPDATE channels SET topic=? WHERE id=?",(text,ch["id"]))
        updated=channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone())
        emit(c,ch["id"],"channel.updated",{"channel":updated})
        return {"message":None,"channel":updated}
    if command=="invite":
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): fail(400,"invalid invite")
        u=db().execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
        if not u or not role_of(u["id"],ch["workspace_id"]): fail(400,"invalid invite")
        if not is_ch_member(u["id"],ch["id"]):
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],u["id"],now()))
            emit(c,ch["id"],"member.joined",{"user_id":u["id"],"user":user_obj(u)})
        return {"message":None,"channel":channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()),"invited_user":user_obj(u)}
    if command in ("archive","unarchive"):
        if uid!=w["owner_id"]: fail(403,"forbidden")
        want=1 if command=="archive" else 0
        if ch["is_archived"]!=want:
            c.execute("UPDATE channels SET is_archived=? WHERE id=?",(want,ch["id"]))
            emit(c,ch["id"],"channel.archived" if want else "channel.unarchived",{"channel":channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone())})
        return {"message":None,"channel":channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone())}
    return None

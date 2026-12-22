from aiohttp import web
import json
from core import getdb,tx,fail,now,as_id,parse_body,get_channel,not_archived,need_access,can_access,message_obj,user_obj,emit,enc_cursor,dec_cursor,role_of
routes=web.RouteTableDef()

async def body(req):
    try:
        raw=await req.read()
        x=json.loads(raw.decode() if raw else "{}")
    except Exception:
        fail(400,"invalid JSON")
    if not isinstance(x,dict):
        fail(400,"body must be an object")
    return x

def lim(req):
    v=req.query.get("limit")
    if v is None or v=="": return 50
    if not v.isdigit() or not 1<=int(v)<=200: fail(400,"invalid limit")
    return int(v)

def msg(c,mid):
    r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    return message_obj(c,r) if r and not r["deleted"] else None

def check_message(c,mid):
    r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: fail(404,"message not found")
    ch=get_channel(c,r["channel_id"])
    return r,ch



def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith("/") or raw.startswith("//"):
            return (None,None)
        rest=raw[1:]
        if not rest:
            return ("","")
        if rest.startswith(" ") or rest.startswith("\t"):
            return ("",rest.strip())
        parts=rest.split(None,1)
        cmd=parts[0]
        text=parts[1].strip() if len(parts)>1 else ""
        if cmd not in ("me","shrug","topic","invite","archive","unarchive"):
            return (cmd,text)
        return (cmd,text)
    except Exception:
        return (None,None)

def _command_response(c,ch,uid,cmd,text):
    from core import role_of, is_ch_member, channel_obj, user_obj, emit
    role=role_of(c,ch["workspace_id"],uid)
    if cmd=="me":
        if not text: fail(400,"command text required")
        return None
    if cmd=="shrug":
        return None
    if cmd=="topic":
        if not (is_ch_member(c,ch["id"],uid) or role=="owner"): fail(403,"forbidden")
        if len(text)>250: fail(400,"invalid topic")
        with tx() as c:
            c.execute("UPDATE channels SET topic=? WHERE id=?",(text,ch["id"]))
            ch=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            emit(c,ch["id"],"channel.updated",{"channel":channel_obj(ch)})
        return {"message":None,"channel":channel_obj(ch)}
    if cmd in ("archive","unarchive"):
        if role!="owner": fail(403,"forbidden")
        want=cmd=="archive"
        with tx() as c:
            changed=bool(ch["is_archived"]) != want
            if changed: c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(want),ch["id"]))
            ch=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            if changed: emit(c,ch["id"],"channel."+("archived" if cmd=="archive" else "unarchived"),{"channel":channel_obj(ch)})
        return {"message":None,"channel":channel_obj(ch)}
    if cmd=="invite":
        import re
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): fail(400,"invalid invite")
        u=c.execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
        if not u or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(ch["workspace_id"],u["id"])).fetchone(): fail(400,"invalid invite")
        with tx() as c:
            added=not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],u["id"])).fetchone()
            if added:
                c.execute("INSERT INTO channel_members VALUES(?,?,?)",(ch["id"],u["id"],now()))
                emit(c,ch["id"],"member.joined",{"user_id":u["id"],"user":user_obj(u)})
        return {"message":None,"invited_user":user_obj(u),"channel":channel_obj(ch)}
    fail(400,"unknown command")
@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post_message(request):
    c=getdb(); ch=get_channel(c,as_id(request.match_info["id"]))
    b=await body(request); text=b.get("body")
    if not isinstance(text,str) or not text.strip(): fail(400,"invalid body")
    cmd,cmdtext=command_of(text)
    if ch["is_archived"] and cmd!="unarchive":
        not_archived(ch)
    need_access(c,ch["id"],request["user"]["id"])
    if cmd is not None:
        if cmd not in ("me","shrug","topic","invite","archive","unarchive"): fail(400,"unknown command")
        if cmd in ("topic","invite","archive","unarchive"):
            result=_command_response(c,ch,request["user"]["id"],cmd,cmdtext)
            return web.json_response(result,status=201)
        if cmd=="me":
            if not cmdtext: fail(400,"command text required")
        elif cmd=="shrug":
            text=(cmdtext+" " if cmdtext else "")+"¯\\_(ツ)_/¯"
    parent=b.get("parent_id")
    file_ids=b.get("file_ids")
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list) or len(set(map(str,file_ids))) != len(file_ids):
        fail(400,"invalid files")
    file_nums=[]
    for fid in file_ids:
        fi=as_id(fid)
        if fi is None: fail(400,"invalid file")
        f=c.execute("SELECT uploader_id,message_id FROM files WHERE id=?",(fi,)).fetchone()
        if not f or f["uploader_id"]!=request["user"]["id"] or f["message_id"] is not None:
            fail(400,"invalid file")
        file_nums.append(fi)
    if parent is not None:
        pid=as_id(parent)
        if pid is None: fail(400,"invalid parent")
        pr=c.execute("SELECT * FROM messages WHERE id=?",(pid,)).fetchone()
        if not pr or pr["deleted"]: fail(404,"parent not found")
        if pr["channel_id"]!=ch["id"]: fail(400,"parent channel mismatch")
    with tx() as c:
        t=now()
        c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(ch["id"],request["user"]["id"],text,as_id(parent) if parent is not None else None,t))
        mid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        for pos,fi in enumerate(file_nums):
            c.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,fi))
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        mo=message_obj(c,r)
        for mention_uid in __import__("core").resolve_mentions(c,text,ch["id"],request["user"]["id"]):
            if int(mention_uid) != int(r["author_id"]):
                c.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_uid))
        c.execute("DELETE FROM mentions WHERE message_id=? AND user_id=?",(mid,request["user"]["id"]))
        mo=message_obj(c,r)
        kind="message.reply" if parent is not None else "message.created"
        fields={"message":mo}
        if parent is not None: fields["parent_id"]=as_id(parent)
        eid,payload=emit(c,ch["id"],kind,fields)
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
        mo=message_obj(c,c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())
    return web.json_response({"message":mo},status=201)

@routes.get("/api/channels/{id:[0-9]+}/messages")
async def list_messages(request):
    c=getdb(); ch=get_channel(c,as_id(request.match_info["id"]))
    need_access(c,ch["id"],request["user"]["id"]); n=lim(request)
    cur=dec_cursor(request.query.get("cursor"),"messages")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"
    args=[ch["id"]]
    if cur is not None: q+=" AND id<?"; args.append(cur)
    q+=" ORDER BY id DESC LIMIT ?"; args.append(n+1)
    rows=list(c.execute(q,args)); more=len(rows)>n
    rows=rows[:n]
    return web.json_response({"messages":[message_obj(c,x) for x in rows],"next_cursor":enc_cursor("messages",rows[-1]["id"]) if more else None})

@routes.get("/api/messages/{id:[0-9]+}/replies")
async def list_replies(request):
    c=getdb(); parent,ch=check_message(c,as_id(request.match_info["id"]))
    if parent["deleted"]: fail(404,"message not found")
    need_access(c,ch["id"],request["user"]["id"]); n=lim(request)
    cur=dec_cursor(request.query.get("cursor"),"replies")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id=? AND deleted=0"
    args=[ch["id"],parent["id"]]
    if cur is not None: q+=" AND id>?"; args.append(cur)
    q+=" ORDER BY id ASC LIMIT ?"; args.append(n+1)
    rows=list(c.execute(q,args)); more=len(rows)>n; rows=rows[:n]
    return web.json_response({"replies":[message_obj(c,x) for x in rows],"next_cursor":enc_cursor("replies",rows[-1]["id"]) if more else None})

@routes.patch("/api/messages/{id:[0-9]+}")
async def edit_message(request):
    c=getdb(); r,ch=check_message(c,as_id(request.match_info["id"])); not_archived(ch)
    need_access(c,ch["id"],request["user"]["id"])
    if r["author_id"]!=request["user"]["id"]: fail(403,"forbidden")
    if r["deleted"]: fail(409,"message deleted")
    b=await body(request); text=b.get("body")
    if not isinstance(text,str) or not text.strip(): fail(400,"invalid body")
    with tx() as c:
        t=now(); c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(text,t,r["id"]))
        c.execute("DELETE FROM mentions WHERE message_id=?",(r["id"],))
        for mention_uid in __import__("core").resolve_mentions(c,text,ch["id"],request["user"]["id"]):
            if int(mention_uid) != int(r["author_id"]):
                c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(r["id"],mention_uid))
        r=c.execute("SELECT * FROM messages WHERE id=?",(r["id"],)).fetchone()
        updated_message=message_obj(c,r)
        eid,_=emit(c,ch["id"],"message.updated",{"message":updated_message})
        ev=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id=?",(ch["id"],eid)).fetchone()
        payload=__import__("json").loads(ev["payload"])
        payload["message"]=updated_message
        c.execute("UPDATE events SET payload=? WHERE seq=?",(__import__("json").dumps(payload,separators=(",",":")),ev["seq"]))
    committed=getdb().execute("SELECT * FROM messages WHERE id=?",(r["id"],)).fetchone()
    return web.json_response({"message":message_obj(getdb(),committed)})

@routes.delete("/api/messages/{id:[0-9]+}")
async def delete_message(request):
    c=getdb(); r,ch=check_message(c,as_id(request.match_info["id"])); not_archived(ch)
    if not can_access(c,ch["id"],request["user"]["id"]): fail(403,"forbidden")
    if r["author_id"]!=request["user"]["id"] and role_of(c,ch["workspace_id"],request["user"]["id"])!="owner": fail(403,"forbidden")
    if not r["deleted"]:
        with tx() as c:
            c.execute("UPDATE messages SET deleted=1 WHERE id=?",(r["id"],))
            from core import scrub_events
            scrub_events(c,r)
            emit(c,ch["id"],"message.deleted",{"message_id":r["id"],"parent_id":r["parent_id"],"message":{"id":r["id"],"channel_id":ch["id"],"parent_id":r["parent_id"]}})
    return web.json_response({"deleted":True})

@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def add_reaction(request):
    c=getdb(); r,ch=check_message(c,as_id(request.match_info["id"])); not_archived(ch)
    if r["deleted"]: fail(404,"message not found")
    need_access(c,ch["id"],request["user"]["id"])
    b=await body(request); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: fail(400,"invalid emoji")
    with tx() as c:
        before=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],request["user"]["id"],emoji)).fetchone()
        if not before:
            c.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(r["id"],request["user"]["id"],emoji))
            reactions=message_obj(c,r)["reactions"]; emit(c,ch["id"],"reaction.added",{"message_id":r["id"],"emoji":emoji,"user_id":request["user"]["id"],"reactions":reactions})
        reactions=message_obj(c,r)["reactions"]
    return web.json_response({"reactions":reactions})

@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def remove_reaction(request):
    c=getdb(); r,ch=check_message(c,as_id(request.match_info["id"])); not_archived(ch); need_access(c,ch["id"],request["user"]["id"])
    emoji=request.match_info["emoji"]
    with tx() as c:
        had=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],request["user"]["id"],emoji)).fetchone()
        if had:
            c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],request["user"]["id"],emoji))
            reactions=message_obj(c,r)["reactions"]; emit(c,ch["id"],"reaction.removed",{"message_id":r["id"],"emoji":emoji,"user_id":request["user"]["id"],"reactions":reactions})
        reactions=message_obj(c,r)["reactions"]
    return web.json_response({"reactions":reactions})

@routes.get("/api/search")
async def search(request):
    c=getdb(); q=request.query.get("q","").strip()
    if not q: fail(400,"query required")
    n=lim(request); cur=dec_cursor(request.query.get("cursor"),"search")
    wid=request.query.get("workspace_id")
    if wid is not None and (not wid.isdigit() or not c.execute("SELECT 1 FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE w.id=? AND m.user_id=?",(int(wid),request["user"]["id"])).fetchone()):
        if not wid.isdigit(): fail(400,"invalid workspace")
        return web.json_response({"results":[],"next_cursor":None})
    rows=[]
    for r in c.execute("SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ESCAPE '\\' ORDER BY id DESC",("%"+q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%",)):
        if wid and r["channel_id"] and c.execute("SELECT workspace_id FROM channels WHERE id=?",(r["channel_id"],)).fetchone()["workspace_id"]!=int(wid): continue
        if can_access(c,r["channel_id"],request["user"]["id"]) and (cur is None or r["id"]<cur): rows.append(r)
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({"results":[message_obj(c,r) for r in rows],"next_cursor":enc_cursor("search",rows[-1]["id"]) if more else None})

@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin(request):
    c=getdb(); r,ch=check_message(c,as_id(request.match_info["id"])); not_archived(ch); need_access(c,ch["id"],request["user"]["id"])
    if r["deleted"]: fail(404,"message not found")
    old=c.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
    if old: return web.json_response({"pin":{"message_id":old["message_id"],"pinned_by":old["pinned_by"],"pinned_at":old["pinned_at"]}})
    t=now()
    with tx() as c: c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(r["id"],ch["id"],request["user"]["id"],t))
    return web.json_response({"pin":{"message_id":r["id"],"pinned_by":request["user"]["id"],"pinned_at":t}})

@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin(request):
    c=getdb(); r,ch=check_message(c,as_id(request.match_info["id"])); not_archived(ch); need_access(c,ch["id"],request["user"]["id"])
    if r["deleted"]: fail(404,"message not found")
    with tx() as c: c.execute("DELETE FROM pins WHERE message_id=?",(r["id"],))
    return web.json_response({"unpinned":True})

@routes.get("/api/channels/{id:[0-9]+}/pins")
async def list_pins(request):
    c=getdb(); ch=get_channel(c,as_id(request.match_info["id"])); need_access(c,ch["id"],request["user"]["id"]); n=lim(request); cur=dec_cursor(request.query.get("cursor"),"pins")
    q="SELECT * FROM pins WHERE channel_id=?"; a=[ch["id"]]
    if cur is not None:q+=" AND id<?";a.append(cur)
    q+=" ORDER BY id DESC LIMIT ?";a.append(n+1)
    rows=list(c.execute(q,a)); more=len(rows)>n; rows=rows[:n]; out=[]
    for x in rows:
        r=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(x["message_id"],)).fetchone()
        if r: out.append({"message":message_obj(c,r),"pinned_by":x["pinned_by"],"pinned_at":x["pinned_at"],"message_id":x["message_id"]})
    return web.json_response({"pins":out,"next_cursor":enc_cursor("pins",rows[-1]["id"]) if more else None})

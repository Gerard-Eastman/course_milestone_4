from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,get_channel,not_archived,need_access,can_access,message_obj,emit,user_by_id,user_obj,enc_cursor,dec_cursor,role_of,resolve_mentions,is_ch_member,channel_obj
routes=web.RouteTableDef()
def uid(r): return int(r["user"]["id"])
def lim(q):
    v=q.get("limit","50")
    if v=="": v="50"
    if not isinstance(v,str) or not v.isdigit() or not 1<=int(v)<=200: fail(400,"invalid limit")
    return int(v)
def msgrow(c,i):
    r=c.execute("SELECT * FROM messages WHERE id=?",(i,)).fetchone()
    if not r: fail(404,"message not found")
    return r
def reactions(c,i):
    out=[]
    for r in c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(i,)):
        z=next((x for x in out if x["emoji"]==r["emoji"]),None)
        if not z:
            z={"emoji":r["emoji"],"count":0,"user_ids":[]}; out.append(z)
        z["count"]+=1; z["user_ids"].append(int(r["user_id"]))
    return out

def command_of(raw):
    if not isinstance(raw,str) or not raw.startswith("/") or raw.startswith("//"):
        return (None,None)
    tail=raw[1:]
    if not tail or tail.startswith(" ") or tail.startswith("\\t"):
        fail(400,"invalid command")
    parts=tail.split(None,1)
    cmd=parts[0]
    text=parts[1].strip() if len(parts)>1 else ""
    if cmd not in ("me","shrug","topic","invite","archive","unarchive"):
        fail(400,"unknown command")
    return cmd,text

def side_effect_command(c,ch,caller,cmd,text):
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if cmd=="me":
        if not text: fail(400,"/me requires text")
        return None
    if cmd=="shrug":
        return None
    if cmd=="topic":
        if not is_ch_member(c,ch["id"],caller) and (not w or int(w["owner_id"])!=caller): fail(403,"forbidden")
        if len(text)>250: fail(400,"invalid topic")
        with tx(c):
            c.execute("UPDATE channels SET topic=? WHERE id=?",(text,ch["id"]))
            r=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            emit(c,ch["id"],"channel.updated",{"channel":channel_obj(r)})
        return {"message":None,"channel":channel_obj(r)}
    if cmd=="invite":
        import re
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): fail(400,"invalid invite")
        u=c.execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
        if not u or not w or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],u["id"])).fetchone(): fail(400,"invalid invite")
        inserted=False
        with tx(c):
            if not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],u["id"])).fetchone():
                c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],u["id"],now()))
                emit(c,ch["id"],"member.joined",{"user_id":int(u["id"]),"user":user_obj(u)})
                inserted=True
        return {"message":None,"channel":channel_obj(ch),"invited_user":user_obj(u)}
    if cmd in ("archive","unarchive"):
        if not w or int(w["owner_id"])!=caller: fail(403,"forbidden")
        value=cmd=="archive"
        changed=bool(int(ch["is_archived"])!=int(value))
        with tx(c):
            c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),ch["id"]))
            r=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            if changed: emit(c,ch["id"],"channel.archived" if value else "channel.unarchived",{"channel":channel_obj(r)})
        return {"message":None,"channel":channel_obj(r)}
    return None

@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post_message(request):
    b=await parse_body(request); c=db(); ch=get_channel(c,int(request.match_info["id"]))
    body=b.get("body")
    cmd,text=command_of(body)
    if ch["is_archived"] and cmd!="unarchive":
        c.close(); fail(423,"channel is archived")
    if cmd=="unarchive":
        if not c.execute("SELECT 1 FROM workspaces WHERE id=? AND owner_id=?",(ch["workspace_id"],uid(request))).fetchone(): c.close(); fail(403,"forbidden")
    else:
        not_archived(ch)
    need_access(c,ch["id"],uid(request))
    if not isinstance(body,str) or not body.strip(): c.close(); fail(400,"invalid body")
    if cmd in ("topic","invite","archive","unarchive"):
        result=side_effect_command(c,ch,uid(request),cmd,text); c.close()
        return web.json_response(result,status=201)
    if cmd=="me" and not text: c.close(); fail(400,"/me requires text")
    if cmd=="shrug":
        body=(text+" " if text else "")+"¯\\_(ツ)_/¯"
    elif cmd=="me":
        body=body
    parent=b.get("parent_id")
    if parent is not None:
        parent=as_id(parent)
        if parent is None: c.close(); fail(400,"invalid parent")
        pr=msgrow(c,parent)
        if pr["deleted"]: c.close(); fail(404,"parent not found")
        if int(pr["channel_id"])!=ch["id"]: c.close(); fail(400,"parent channel mismatch")
    files=b.get("file_ids")
    if files is None: files=[]
    if not isinstance(files,list): c.close(); fail(400,"invalid files")
    normalized=[]
    for fid in files:
        value=as_id(fid)
        if value is None: c.close(); fail(400,"invalid file")
        normalized.append(value)
    if len(set(normalized)) != len(normalized): c.close(); fail(400,"invalid file")
    files=normalized
    for fid in files:
        if not c.execute("SELECT 1 FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL",(fid,uid(request))).fetchone():
            c.close(); fail(400,"invalid file")
    with tx(c):
        t=now(); x=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(ch["id"],uid(request),body,parent,t)); mid=x.lastrowid
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        for pos,fid in enumerate(files): c.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,fid))
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        kind="message.reply" if parent is not None else "message.created"
        for mention_user in resolve_mentions(c,body,ch["id"],uid(request)):
            c.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(x.lastrowid,mention_user))
        frame=emit(c,ch["id"],kind,{"message":message_obj(c,r)})
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(frame["event_id"],x.lastrowid))
        r=c.execute("SELECT * FROM messages WHERE id=?",(x.lastrowid,)).fetchone()
        fields={"message":message_obj(c,r)}
        if parent is not None: fields["parent_id"]=parent
        c.execute("UPDATE events SET payload=? WHERE channel_id=? AND event_id=?",(__import__("json").dumps(dict(frame,**fields),separators=(",",":")),ch["id"],frame["event_id"]))
    out=message_obj(c,r); c.close()
    return web.json_response({"message":out},status=201)

@routes.get("/api/channels/{id:[0-9]+}/messages")
async def list_messages(request):
    c=db(); ch=get_channel(c,int(request.match_info["id"])); need_access(c,ch["id"],uid(request)); n=lim(request.query); last=dec_cursor(request.query.get("cursor"),"messages")
    rows=c.execute("SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 AND id<? ORDER BY id DESC LIMIT ?",(ch["id"],last or 9223372036854775807,n+1)).fetchall()
    more=len(rows)>n; rows=rows[:n]; out={"messages":[message_obj(c,r) for r in rows],"next_cursor":enc_cursor("messages",rows[-1]["id"]) if more else None}; c.close(); return web.json_response(out)

@routes.get("/api/messages/{id:[0-9]+}/replies")
async def list_replies(request):
    c=db(); parent=msgrow(c,int(request.match_info["id"]))
    if parent["deleted"]: c.close(); fail(404,"message not found")
    need_access(c,parent["channel_id"],uid(request)); n=lim(request.query); last=dec_cursor(request.query.get("cursor"),"replies")
    rows=c.execute("SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id ASC LIMIT ?",(parent["id"],last,n+1)).fetchall()
    more=len(rows)>n; rows=rows[:n]; out={"replies":[message_obj(c,r) for r in rows],"next_cursor":enc_cursor("replies",rows[-1]["id"]) if more else None}; c.close(); return web.json_response(out)

@routes.patch("/api/messages/{id:[0-9]+}")
async def edit_message(request):
    b=await parse_body(request); c=db(); r=msgrow(c,int(request.match_info["id"])); ch=not_archived(get_channel(c,r["channel_id"]))
    if int(r["author_id"])!=uid(request): c.close(); fail(403,"forbidden")
    if r["deleted"]: c.close(); fail(409,"message deleted")
    body=b.get("body")
    if not isinstance(body,str) or not body.strip(): c.close(); fail(400,"invalid body")
    with tx(c):
        t=now(); c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,t,r["id"])); c.execute("DELETE FROM mentions WHERE message_id=?",(r["id"],))
        for mid in resolve_mentions(c,body,ch["id"],uid(request)): c.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(r["id"],mid))
        rr=c.execute("SELECT * FROM messages WHERE id=?",(r["id"],)).fetchone(); emit(c,ch["id"],"message.updated",{"message":message_obj(c,rr)})
    out=message_obj(c,rr); c.close(); return web.json_response({"message":out})

@routes.delete("/api/messages/{id:[0-9]+}")
async def delete_message(request):
    c=db(); r=msgrow(c,int(request.match_info["id"])); ch=not_archived(get_channel(c,r["channel_id"])); u=uid(request); w=c.execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if int(r["author_id"])!=u and int(w["owner_id"])!=u: c.close(); fail(403,"forbidden")
    if not r["deleted"]:
        with tx(c):
            c.execute("UPDATE messages SET deleted=1,body='' WHERE id=?",(r["id"],))
            from core import scrub_events
            scrub_events(c,r)
            emit(c,ch["id"],"message.deleted",{"message_id":r["id"],"parent_id":r["parent_id"],"message":{"id":int(r["id"]),"channel_id":int(ch["id"]),"parent_id":r["parent_id"]}})
    c.close(); return web.json_response({"deleted":True})

@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def add_reaction(request):
    b=await parse_body(request); c=db(); r=msgrow(c,int(request.match_info["id"]))
    if r["deleted"]: c.close(); fail(404,"message not found")
    ch=not_archived(get_channel(c,r["channel_id"])); need_access(c,ch["id"],uid(request)); e=b.get("emoji")
    if not isinstance(e,str) or not e: c.close(); fail(400,"invalid emoji")
    fresh=not c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],uid(request),e)).fetchone()
    with tx(c):
        if fresh:
            c.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(r["id"],uid(request),e))
            emit(c,ch["id"],"reaction.added",{"message_id":r["id"],"emoji":e,"user_id":uid(request),"reactions":reactions(c,r["id"])})
    out=reactions(c,r["id"]); c.close(); return web.json_response({"reactions":out})

@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def remove_reaction(request):
    c=db(); r=msgrow(c,int(request.match_info["id"]))
    if r["deleted"]: c.close(); fail(404,"message not found")
    ch=not_archived(get_channel(c,r["channel_id"])); need_access(c,ch["id"],uid(request)); e=request.match_info["emoji"]
    fresh=bool(c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],uid(request),e)).fetchone())
    with tx(c):
        if fresh:
            c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],uid(request),e))
            emit(c,ch["id"],"reaction.removed",{"message_id":r["id"],"emoji":e,"user_id":uid(request),"reactions":reactions(c,r["id"])})
    out=reactions(c,r["id"]); c.close(); return web.json_response({"reactions":out})

@routes.get("/api/search")
async def search(request):
    c=db(); q=request.query.get("q","").strip()
    if not q: c.close(); fail(400,"query required")
    n=lim(request.query); last=dec_cursor(request.query.get("cursor"),"search"); wid=request.query.get("workspace_id")
    if wid is not None:
        if not wid.isdigit(): c.close(); fail(400,"invalid workspace")
        if not c.execute("SELECT 1 FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE w.id=? AND m.user_id=?",(int(wid),uid(request))).fetchone(): c.close(); return web.json_response({"results":[],"next_cursor":None})
    rows=c.execute("SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND m.id<? AND lower(m.body) LIKE lower(?) ESCAPE ? ORDER BY m.id DESC LIMIT ?",(last or 9223372036854775807,"%"+q.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%","\\",n+1)).fetchall()
    rows=[r for r in rows if can_access(c,r["channel_id"],uid(request)) and (wid is None or int(r["channel_id"]) in [x["id"] for x in c.execute("SELECT id FROM channels WHERE workspace_id=?",(int(wid),)).fetchall()])]
    more=len(rows)>n; rows=rows[:n]; out={"results":[message_obj(c,r) for r in rows],"next_cursor":enc_cursor("search",rows[-1]["id"]) if more else None}; c.close(); return web.json_response(out)

@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin(request):
    c=db(); r=msgrow(c,int(request.match_info["id"]))
    if r["deleted"]: c.close(); fail(404,"message not found")
    ch=not_archived(get_channel(c,r["channel_id"])); need_access(c,ch["id"],uid(request))
    x=c.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
    if not x:
        with tx(c): c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(r["id"],ch["id"],uid(request),now()))
        x=c.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
    out={"message_id":int(x["message_id"]),"pinned_by":int(x["pinned_by"]),"pinned_at":x["pinned_at"]}; c.close(); return web.json_response({"pin":out})

@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin(request):
    c=db(); r=msgrow(c,int(request.match_info["id"]))
    if r["deleted"]: c.close(); fail(404,"message not found")
    ch=not_archived(get_channel(c,r["channel_id"])); need_access(c,ch["id"],uid(request))
    with tx(c): c.execute("DELETE FROM pins WHERE message_id=?",(r["id"],))
    c.close(); return web.json_response({"unpinned":True})

@routes.get("/api/channels/{id:[0-9]+}/pins")
async def list_pins(request):
    c=db(); ch=get_channel(c,int(request.match_info["id"])); need_access(c,ch["id"],uid(request)); n=lim(request.query); last=dec_cursor(request.query.get("cursor"),"pins")
    rows=c.execute("SELECT * FROM pins WHERE channel_id=? AND id<? ORDER BY id DESC LIMIT ?",(ch["id"],last or 9223372036854775807,n+1)).fetchall()
    out=[]
    for x in rows[:n]:
        r=msgrow(c,x["message_id"])
        if not r["deleted"]: out.append({"message":message_obj(c,r),"pinned_by":int(x["pinned_by"]),"pinned_at":x["pinned_at"],"message_id":int(x["message_id"])})
    more=len(rows)>n; result={"pins":out,"next_cursor":enc_cursor("pins",rows[n-1]["id"]) if more and rows[:n] else None}; c.close(); return web.json_response(result)

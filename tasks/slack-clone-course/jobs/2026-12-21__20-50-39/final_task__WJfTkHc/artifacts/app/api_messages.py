from aiohttp import web
from core import *
from server import routes, response

def limit_value(request):
    x=request.query.get("limit")
    if x is None or x=="": return 50
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: fail(400,"invalid limit")
    return int(x)

def msg_row(c, mid):
    return c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()

def reactions_obj(c, mid):
    out=[]
    for r in c.execute("SELECT emoji FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)):
        if not any(x["emoji"]==r["emoji"] for x in out):
            users=[x["user_id"] for x in c.execute("SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid",(mid,r["emoji"]))]
            out.append({"emoji":r["emoji"],"count":len(users),"user_ids":users})
    return out

def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith("/") or raw.startswith("//"): return (None,None)
        m=re.match(r"^/([^\s]*)(?:\s+(.*))?$",raw,re.S)
        if not m: return (None,None)
        cmd=m.group(1); text=(m.group(2) or "").strip()
        if cmd not in ("me","shrug","topic","invite","archive","unarchive"): fail(400,"unknown command")
        return cmd,text
    except AppError:
        raise
    except Exception:
        return (None,None)

def side_effect_command(c,ch,uid,cmd,text):
    ws=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    if cmd=="topic":
        if not is_ch_member(c,ch["id"],uid) and ws["owner_id"]!=uid: fail(403,"forbidden")
        if len(text)>250: fail(400,"invalid topic")
        c.execute("UPDATE channels SET topic=? WHERE id=?",(text,ch["id"]))
        ch=get_channel(c,ch["id"]); emit(c,ch["id"],"channel.updated",{"channel":channel_obj(ch)})
        return {"message":None,"channel":channel_obj(ch)}
    if cmd=="invite":
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): fail(400,"invalid invite")
        u=c.execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
        if not u or not role_of(c,ch["workspace_id"],u["id"]): fail(400,"invalid invite")
        if not is_ch_member(c,ch["id"],u["id"]):
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],u["id"],now()))
            emit(c,ch["id"],"member.joined",{"user_id":u["id"],"user":user_obj(u)})
        return {"message":None,"channel":channel_obj(get_channel(c,ch["id"])),"invited_user":user_obj(u)}
    if ws["owner_id"]!=uid: fail(403,"forbidden")
    value=cmd=="archive"
    changed=bool(ch["is_archived"])!=value
    c.execute("UPDATE channels SET is_archived=? WHERE id=?",(int(value),ch["id"]))
    ch=get_channel(c,ch["id"])
    if changed: emit(c,ch["id"],"channel.archived" if value else "channel.unarchived",{"channel":channel_obj(ch)})
    return {"message":None,"channel":channel_obj(ch)}

@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post_message(request):
    b=await parse_body(request); cid=int(request.match_info["id"]); uid=request["user"]["id"]
    with tx() as c:
        ch=get_channel(c,cid); cmd,text=command_of(b.get("body"))
        if ch["is_archived"] and cmd=="unarchive":
            if role_of(c,ch["workspace_id"],uid) != "owner": fail(403,"forbidden")
        else: not_archived(ch)
        need_access(c,cid,uid)
        body=b.get("body")
        if cmd=="me" and not text: fail(400,"invalid command")
        if cmd=="shrug":
            body=text+" ¯\\_(ツ)_/¯" if text else "¯\\_(ツ)_/¯"
        elif cmd in ("topic","invite","archive","unarchive"):
            return response(side_effect_command(c,ch,uid,cmd,text),201)
        if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
        file_ids=b.get("file_ids")
        if file_ids is None: file_ids=[]
        if not isinstance(file_ids,list): fail(400,"invalid file_ids")
        checked=[]
        for raw_id in file_ids:
            fid=as_id(raw_id)
            if fid is None or fid in checked: fail(400,"invalid file_ids")
            if not c.execute("SELECT id FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL",(fid,uid)).fetchone(): fail(400,"invalid file_ids")
            checked.append(fid)
        pid=b.get("parent_id")
        if pid is not None:
            pid=as_id(pid)
            if pid is None: fail(400,"invalid parent_id")
            p=msg_row(c,pid)
            if not p or p["deleted"]: fail(404,"parent not found")
            if p["channel_id"]!=cid: fail(400,"parent channel mismatch")
        cur=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(cid,uid,body,pid,now()))
        mid=cur.lastrowid
        for pos,fid in enumerate(checked): c.execute("UPDATE files SET message_id=?,pos=? WHERE id=?",(mid,pos,fid))
        for mentioned in resolve_mentions(c,body,uid,ch["workspace_id"],cid): c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        kind="message.reply" if pid is not None else "message.created"
        eid,_=emit(c,cid,kind,{"message":message_obj(c,msg_row(c,mid)),**({"parent_id":pid} if pid is not None else {})})
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
        m=message_obj(c,msg_row(c,mid))
    return response({"message":m},201)

@routes.get("/api/channels/{id:[0-9]+}/messages")
async def list_messages(request):
    cid=int(request.match_info["id"]); uid=request["user"]["id"]; lim=limit_value(request)
    c=db(); ch=get_channel(c,cid); need_access(c,cid,uid); last=dec_cursor(request.query.get("cursor"),"messages")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"
    args=[cid]
    if last is not None: q+=" AND id<?"; args.append(last)
    q+=" ORDER BY id DESC LIMIT ?"; args.append(lim+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    out=[message_obj(c,r) for r in rows]; nxt=enc_cursor("messages",rows[-1]["id"]) if more and rows else None; c.close()
    return response({"messages":out,"next_cursor":nxt})

@routes.get("/api/messages/{id:[0-9]+}/replies")
async def list_replies(request):
    pid=int(request.match_info["id"]); lim=limit_value(request); c=db(); p=msg_row(c,pid)
    if not p or p["deleted"]: c.close(); fail(404,"message not found")
    need_access(c,p["channel_id"],request["user"]["id"]); last=dec_cursor(request.query.get("cursor"),"replies")
    q="SELECT * FROM messages WHERE parent_id=? AND deleted=0"; args=[pid]
    if last is not None: q+=" AND id>?"; args.append(last)
    q+=" ORDER BY id ASC LIMIT ?"; args.append(lim+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    out=[message_obj(c,r) for r in rows]; nxt=enc_cursor("replies",rows[-1]["id"]) if more and rows else None; c.close()
    return response({"replies":out,"next_cursor":nxt})

@routes.patch("/api/messages/{id:[0-9]+}")
async def edit_message(request):
    b=await parse_body(request); body=b.get("body"); mid=int(request.match_info["id"])
    with tx() as c:
        r=msg_row(c,mid)
        if not r: fail(404,"message not found")
        ch=get_channel(c,r["channel_id"]); not_archived(ch)
        if r["deleted"]: fail(409,"message deleted")
        if r["author_id"]!=request["user"]["id"]: fail(403,"forbidden")
        if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
        edited=now(); c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,edited,mid))
        c.execute("DELETE FROM mentions WHERE message_id=?",(mid,))
        for mentioned in resolve_mentions(c,body,r["author_id"],ch["workspace_id"],ch["id"]):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        m=message_obj(c,msg_row(c,mid)); emit(c,ch["id"],"message.updated",{"message":m})
    return response({"message":m})

@routes.delete("/api/messages/{id:[0-9]+}")
async def delete_message(request):
    mid=int(request.match_info["id"])
    with tx() as c:
        r=msg_row(c,mid)
        if not r: fail(404,"message not found")
        ch=get_channel(c,r["channel_id"]); not_archived(ch)
        role=role_of(c,ch["workspace_id"],request["user"]["id"])
        if r["deleted"]: return response({"deleted":True})
        if r["author_id"]!=request["user"]["id"] and role!="owner": fail(403,"forbidden")
        c.execute("UPDATE messages SET deleted=1 WHERE id=?",(mid,))
        old_events=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND kind IN ('message.created','message.reply','message.updated')",(ch["id"],)).fetchall()
        for ev in old_events:
            try:
                payload=json.loads(ev["payload"])
                msg=payload.get("message")
                if isinstance(msg,dict) and msg.get("id")==mid:
                    msg["body"]=""
                    msg["files"]=[]
                    c.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(payload,separators=(",",":")),ev["seq"]))
            except Exception:
                pass
        emit(c,ch["id"],"message.deleted",{"message_id":mid,"parent_id":r["parent_id"],"message":{"id":mid,"channel_id":ch["id"],"parent_id":r["parent_id"]}})
    return response({"deleted":True})

@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def add_reaction(request):
    b=await parse_body(request); emoji=b.get("emoji"); mid=int(request.match_info["id"])
    if not isinstance(emoji,str) or not emoji: fail(400,"invalid emoji")
    with tx() as c:
        r=msg_row(c,mid)
        if not r or r["deleted"]: fail(404,"message not found")
        ch=get_channel(c,r["channel_id"]); not_archived(ch); need_access(c,ch["id"],request["user"]["id"])
        exists=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,request["user"]["id"],emoji)).fetchone()
        if not exists:
            c.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(mid,request["user"]["id"],emoji))
            emit(c,ch["id"],"reaction.added",{"message_id":mid,"emoji":emoji,"user_id":request["user"]["id"],"reactions":reactions_obj(c,mid)})
        vals=reactions_obj(c,mid)
    return response({"reactions":vals})

@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def remove_reaction(request):
    mid=int(request.match_info["id"]); emoji=request.match_info["emoji"]
    with tx() as c:
        r=msg_row(c,mid)
        if not r or r["deleted"]: fail(404,"message not found")
        ch=get_channel(c,r["channel_id"]); not_archived(ch); need_access(c,ch["id"],request["user"]["id"])
        cur=c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,request["user"]["id"],emoji))
        if cur.rowcount:
            vals=reactions_obj(c,mid)
            emit(c,ch["id"],"reaction.removed",{"message_id":mid,"emoji":emoji,"user_id":request["user"]["id"],"reactions":vals})
        else: vals=reactions_obj(c,mid)
    return response({"reactions":vals})

@routes.get("/api/search")
async def search(request):
    q=request.query.get("q","").strip()
    if not q: fail(400,"query required")
    lim=limit_value(request); wid=request.query.get("workspace_id")
    if wid is not None and as_id(wid) is None: fail(400,"invalid workspace_id")
    c=db(); last=dec_cursor(request.query.get("cursor"),"search")
    rows=c.execute("SELECT m.*,ch.workspace_id FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 ORDER BY m.id DESC").fetchall()
    rows=[r for r in rows if q.lower() in r["body"].lower() and (wid is None or r["workspace_id"]==as_id(wid)) and can_access(c,r["channel_id"],request["user"]["id"])]
    if last is not None: rows=[r for r in rows if r["id"]<last]
    more=len(rows)>lim; rows=rows[:lim]; out=[message_obj(c,r) for r in rows]
    nxt=enc_cursor("search",rows[-1]["id"]) if more and rows else None; c.close()
    return response({"results":out,"next_cursor":nxt})

@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin_message(request):
    mid=int(request.match_info["id"])
    with tx() as c:
        r=msg_row(c,mid)
        if not r or r["deleted"]: fail(404,"message not found")
        ch=get_channel(c,r["channel_id"]); not_archived(ch); need_access(c,ch["id"],request["user"]["id"])
        p=c.execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
        if not p:
            t=now(); c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(mid,ch["id"],request["user"]["id"],t)); p=c.execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    return response({"pin":{"message_id":p["message_id"],"pinned_by":p["pinned_by"],"pinned_at":p["pinned_at"]}})

@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin_message(request):
    mid=int(request.match_info["id"])
    with tx() as c:
        r=msg_row(c,mid)
        if not r or r["deleted"]: fail(404,"message not found")
        ch=get_channel(c,r["channel_id"]); not_archived(ch); need_access(c,ch["id"],request["user"]["id"])
        c.execute("DELETE FROM pins WHERE message_id=?",(mid,))
    return response({"unpinned":True})

@routes.get("/api/channels/{id:[0-9]+}/pins")
async def list_pins(request):
    cid=int(request.match_info["id"]); lim=limit_value(request); c=db(); ch=get_channel(c,cid); need_access(c,cid,request["user"]["id"]); last=dec_cursor(request.query.get("cursor"),"pins")
    q="SELECT p.id AS pin_id,p.message_id AS pin_message_id,p.pinned_by AS pin_pinned_by,p.pinned_at AS pin_pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0"; args=[cid]
    if last is not None: q+=" AND p.id<?"; args.append(last)
    q+=" ORDER BY p.id DESC LIMIT ?"; args.append(lim+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    out=[]
    for r in rows:
        mr=msg_row(c,r["pin_message_id"])
        out.append({"message":message_obj(c,mr),"pinned_by":r["pin_pinned_by"],"pinned_at":r["pin_pinned_at"],"message_id":r["pin_message_id"]})
    nxt=enc_cursor("pins",rows[-1]["pin_id"]) if more and rows else None; c.close()
    return response({"pins":out,"next_cursor":nxt})

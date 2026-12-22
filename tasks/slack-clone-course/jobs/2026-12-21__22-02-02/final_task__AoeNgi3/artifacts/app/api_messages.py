from aiohttp import web
from core import *
from server import routes, json_response
def command_of(raw):
    try:
        body=raw.decode() if isinstance(raw,(bytes,bytearray)) else str(raw)
        if not body.startswith("/") or body.startswith("//"): return None,None
        rest=body[1:]
        if not rest or rest[0].isspace(): return "",None
        parts=rest.split(None,1)
        return parts[0],(parts[1].strip() if len(parts)>1 else "")
    except Exception: return None,None
async def side_effect_command(c,caller,command,text):
    uid=caller["id"] if hasattr(caller,"keys") else caller
    w=db().execute("SELECT * FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if command=="topic":
        if not is_ch_member(uid,c["id"]) and (not w or w["owner_id"]!=uid): fail(403,"forbidden")
        if len(text)>250: fail(400,"invalid topic")
        with tx() as x:
            x.execute("UPDATE channels SET topic=? WHERE id=?",(text,c["id"]))
            ch=channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone())
            emit(x,c["id"],"channel.updated",{"channel":ch})
        return {"message":None,"channel":channel_obj(get_channel(c["id"]))}
    if command=="invite":
        if not re.fullmatch(r"@[A-Za-z0-9_]+",text): fail(400,"invalid invite")
        u=db().execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
        if not u or not role_of(u["id"],c["workspace_id"]): fail(400,"invalid invite")
        added=False
        with tx() as x:
            cur=x.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(c["id"],u["id"],now()))
            added=cur.rowcount>0
            if added: emit(x,c["id"],"member.joined",{"user_id":u["id"],"user":user_obj(u)})
        return {"message":None,"channel":channel_obj(get_channel(c["id"])),"invited_user":user_obj(u)}
    if command in ("archive","unarchive"):
        if not w or w["owner_id"]!=uid: fail(403,"forbidden")
        val=1 if command=="archive" else 0
        with tx() as x:
            changed=x.execute("UPDATE channels SET is_archived=? WHERE id=? AND is_archived<>?",(val,c["id"],val))
            if changed.rowcount:
                ch=channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(c["id"],)).fetchone())
                emit(x,c["id"],"channel.archived" if val else "channel.unarchived",{"channel":ch})
        return {"message":None,"channel":channel_obj(get_channel(c["id"]))}
    fail(400,"unknown command")
def limit_cursor(request,kind):
    raw=request.query.get("limit")
    if raw is None or raw=="": n=50
    elif not raw.isdigit() or not 1<=int(raw)<=200: fail(400,"invalid limit")
    else: n=int(raw)
    return n,dec_cursor(request.query.get("cursor"),kind)
def check_message_access(r,uid,write=False):
    c=get_channel(r["channel_id"])
    if write: not_archived(c)
    need_access(uid,c["id"])
    return c
@routes.post("/api/channels/{id}/messages")
async def post_message(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); uid=request["user"]["id"]
    b=parse_body(request); body=b.get("body")
    command,text=command_of(body.encode() if isinstance(body,str) else b"")
    if c["is_archived"] and command!="unarchive": fail(423,"channel is archived")
    if command=="unarchive" and c["is_archived"]:
        w=db().execute("SELECT owner_id FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
        if not w or w["owner_id"]!=uid: fail(403,"forbidden")
    need_access(uid,cid)
    if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
    if command is not None:
        if command=="" or command not in ("me","shrug","topic","invite","archive","unarchive"): fail(400,"unknown command")
        if command=="me" and not text: fail(400,"text required")
        if command=="shrug": body=text+" ¯\\_(ツ)_/¯" if text else "¯\\_(ツ)_/¯"
        elif command in ("topic","invite","archive","unarchive"):
            result=await side_effect_command(c,uid,command,text)
            return json_response(result,201)
        else: body="/me "+text
    file_ids=b.get("file_ids")
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list) or len({as_id(x) for x in file_ids}) != len(file_ids):
        fail(400,"invalid files")
    file_rows=[]
    for raw_fid in file_ids:
        fid=as_id(raw_fid)
        if fid is None: fail(400,"invalid file")
        fr=db().execute("SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL",(fid,uid)).fetchone()
        if not fr: fail(400,"invalid file")
        file_rows.append(fr)
    parent=b.get("parent_id")
    if parent is not None:
        parent=as_id(parent)
        if parent is None: fail(400,"invalid parent")
        pr=db().execute("SELECT * FROM messages WHERE id=?",(parent,)).fetchone()
        if not pr or pr["deleted"]: fail(404,"parent not found")
        if pr["channel_id"]!=cid: fail(400,"parent channel mismatch")
    with tx() as x:
        x.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(cid,uid,body,parent,now()))
        mid=x.execute("SELECT last_insert_rowid()").fetchone()[0]
        for pos,fr in enumerate(file_rows):
            x.execute("UPDATE files SET message_id=?,pos=? WHERE id=? AND message_id IS NULL",(mid,pos,fr["id"]))
        wid=c["workspace_id"]
        for mention_id in resolve_mentions(body,uid,wid,cid):
            x.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_id))
        r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        kind="message.reply" if parent is not None else "message.created"
        fields={"message":message_obj(r)}
        if parent is not None: fields["parent_id"]=parent
        eid,_=emit(x,cid,kind,fields)
        x.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
    return json_response({"message":message_obj(db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())},201)
@routes.get("/api/channels/{id}/messages")
async def list_messages(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    c=get_channel(cid); need_access(request["user"]["id"],cid); n,last=limit_cursor(request,"messages")
    q="SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0"
    args=[cid]
    if last is not None: q+=" AND id<?"; args.append(last)
    rows=db().execute(q+" ORDER BY id DESC LIMIT ?",args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return json_response({"messages":[message_obj(r) for r in rows],"next_cursor":enc_cursor("messages",rows[-1]["id"]) if more and rows else None})
@routes.get("/api/messages/{id}/replies")
async def list_replies(request):
    mid=as_id(request.match_info["id"])
    if mid is None: fail(404,"message not found")
    p=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not p or p["deleted"]: fail(404,"message not found")
    need_access(request["user"]["id"],p["channel_id"]); n,last=limit_cursor(request,"replies")
    q="SELECT * FROM messages WHERE parent_id=? AND deleted=0"; args=[mid]
    if last is not None: q+=" AND id>?"; args.append(last)
    rows=db().execute(q+" ORDER BY id ASC LIMIT ?",args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return json_response({"replies":[message_obj(r) for r in rows],"next_cursor":enc_cursor("replies",rows[-1]["id"]) if more and rows else None})
@routes.patch("/api/messages/{id}")
async def edit_message(request):
    mid=as_id(request.match_info["id"])
    if mid is None: fail(404,"message not found")
    r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: fail(404,"message not found")
    c=check_message_access(r,request["user"]["id"],True)
    if r["deleted"]: fail(409,"message deleted")
    if r["author_id"]!=request["user"]["id"]: fail(403,"forbidden")
    b=parse_body(request); body=b.get("body")
    if not isinstance(body,str) or not body.strip(): fail(400,"invalid body")
    edited=now()
    with tx() as x:
        x.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,edited,mid))
        x.execute("DELETE FROM mentions WHERE message_id=?",(mid,))
        for mention_id in resolve_mentions(body,request["user"]["id"],c["workspace_id"],c["id"]):
            x.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_id))
        nr=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        emit(x,c["id"],"message.updated",{"message":message_obj(nr)})
    return json_response({"message":message_obj(db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())})
@routes.delete("/api/messages/{id}")
async def delete_message(request):
    mid=as_id(request.match_info["id"])
    if mid is None: fail(404,"message not found")
    r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r: fail(404,"message not found")
    c=check_message_access(r,request["user"]["id"],True)
    uid=request["user"]["id"]; w=db().execute("SELECT owner_id FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    if r["author_id"]!=uid and w["owner_id"]!=uid: fail(403,"forbidden")
    if not r["deleted"]:
        with tx() as x:
            x.execute("UPDATE messages SET deleted=1,body='' WHERE id=?",(mid,))
            scrub_events(x,r)
            emit(x,c["id"],"message.deleted",{"message_id":mid,"parent_id":r["parent_id"],"message":{"id":mid,"channel_id":c["id"],"parent_id":r["parent_id"]}})
    return json_response({"deleted":True})
@routes.get("/api/search")
async def search(request):
    q=request.query.get("q","").strip()
    if not q: fail(400,"query required")
    n,last=limit_cursor(request,"search"); uid=request["user"]["id"]
    wid=request.query.get("workspace_id")
    if wid is not None and as_id(wid) is None: fail(400,"invalid workspace_id")
    rows=db().execute("SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '~' ORDER BY m.id DESC",("%"+q.replace("~","~~").replace("%","~%").replace("_","~_")+"%",)).fetchall()
    out=[]
    for r in rows:
        if last is not None and r["id"]>=last: continue
        if wid is not None and r["channel_id"] and c if False else False: pass
        cc=db().execute("SELECT workspace_id FROM channels WHERE id=?",(r["channel_id"],)).fetchone()
        if wid is not None and cc["workspace_id"]!=int(wid): continue
        if can_access(uid,r["channel_id"]): out.append(r)
    more=len(out)>n; out=out[:n]
    return json_response({"results":[message_obj(x) for x in out],"next_cursor":enc_cursor("search",out[-1]["id"]) if more and out else None})
@routes.post("/api/messages/{id}/pin")
async def pin(request):
    mid=as_id(request.match_info["id"])
    if mid is None: fail(404,"message not found")
    r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r or r["deleted"]: fail(404,"message not found")
    c=check_message_access(r,request["user"]["id"],True)
    p=db().execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    if not p:
        with tx() as x:
            x.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(mid,c["id"],request["user"]["id"],now()))
        p=db().execute("SELECT * FROM pins WHERE message_id=?",(mid,)).fetchone()
    return json_response({"pin":{"message_id":p["message_id"],"pinned_by":p["pinned_by"],"pinned_at":p["pinned_at"]}})
@routes.delete("/api/messages/{id}/pin")
async def unpin(request):
    mid=as_id(request.match_info["id"])
    if mid is None: fail(404,"message not found")
    r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r or r["deleted"]: fail(404,"message not found")
    check_message_access(r,request["user"]["id"],True)
    with tx() as x: x.execute("DELETE FROM pins WHERE message_id=?",(mid,))
    return json_response({"unpinned":True})
@routes.get("/api/channels/{id}/pins")
async def list_pins(request):
    cid=as_id(request.match_info["id"])
    if cid is None: fail(404,"channel not found")
    get_channel(cid); need_access(request["user"]["id"],cid); n,last=limit_cursor(request,"pins")
    q="SELECT * FROM pins WHERE channel_id=?"; args=[cid]
    if last is not None: q+=" AND id<?"; args.append(last)
    rows=db().execute(q+" ORDER BY id DESC LIMIT ?",args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    pins=[]
    for p in rows:
        r=db().execute("SELECT * FROM messages WHERE id=? AND deleted=0",(p["message_id"],)).fetchone()
        if r: pins.append({"message":message_obj(r),"pinned_by":p["pinned_by"],"pinned_at":p["pinned_at"],"message_id":p["message_id"]})
    return json_response({"pins":pins,"next_cursor":enc_cursor("pins",rows[-1]["id"]) if more and rows else None})
def reactions(mid):
    rows=db().execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)).fetchall()
    out=[]
    for r in rows:
        x=next((z for z in out if z["emoji"]==r["emoji"]),None)
        if x is None: x={"emoji":r["emoji"],"count":0,"user_ids":[]}; out.append(x)
        x["count"]+=1; x["user_ids"].append(r["user_id"])
    return out
@routes.post("/api/messages/{id}/reactions")
async def add_reaction(request):
    mid=as_id(request.match_info["id"])
    if mid is None: fail(404,"message not found")
    r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r or r["deleted"]: fail(404,"message not found")
    c=check_message_access(r,request["user"]["id"],True); b=parse_body(request); emoji=b.get("emoji")
    if not isinstance(emoji,str) or not emoji: fail(400,"invalid emoji")
    uid=request["user"]["id"]; exists=db().execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone()
    if not exists:
        with tx() as x:
            x.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(mid,uid,emoji))
            emit(x,c["id"],"reaction.added",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":reactions(mid)})
    return json_response({"reactions":reactions(mid)})
@routes.delete("/api/messages/{id}/reactions/{emoji}")
async def remove_reaction(request):
    mid=as_id(request.match_info["id"])
    if mid is None: fail(404,"message not found")
    r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    if not r or r["deleted"]: fail(404,"message not found")
    c=check_message_access(r,request["user"]["id"],True); uid=request["user"]["id"]; emoji=request.match_info["emoji"]
    exists=db().execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji)).fetchone()
    if exists:
        with tx() as x:
            x.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(mid,uid,emoji))
            emit(x,c["id"],"reaction.removed",{"message_id":mid,"emoji":emoji,"user_id":uid,"reactions":reactions(mid)})
    return json_response({"reactions":reactions(mid)})

from aiohttp import web
from urllib.parse import unquote
import re, json
from core import db,tx,fail,parse_body,now,as_id,get_channel,role_of,is_ch_member,user_obj,user_by_id,channel_obj,emit_event,files_of
routes=web.RouteTableDef()
def U(r): return int(r["id"])
def access(c,ch,uid0,write=False):
    role=role_of(c,ch["workspace_id"],uid0)
    if ch["is_dm"]:
        if not is_ch_member(c,ch["id"],uid0): fail(403,"forbidden")
    elif ch["is_private"]:
        if not is_ch_member(c,ch["id"],uid0): fail(403,"forbidden")
    elif not role: fail(403,"forbidden")
    if write and ch["is_archived"]: fail(423,"channel archived")
    return role
def reacts(c,mid):
    rows=c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(mid,)).fetchall()
    out=[]
    for r in rows:
        x=next((z for z in out if z["emoji"]==r["emoji"]),None)
        if not x: x={"emoji":r["emoji"],"count":0,"user_ids":[]}; out.append(x)
        x["count"]+=1; x["user_ids"].append(int(r["user_id"]))
    return out
def msg_obj(c,r):
    u=user_by_id(c,r["author_id"])
    rc=c.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(r["id"],)).fetchone()["n"]
    mentions=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(r["id"],)).fetchall()]
    return {"id":int(r["id"]),"channel_id":int(r["channel_id"]),"author_id":int(r["author_id"]),"author":user_obj(u),
      "body":r["body"],"parent_id":(int(r["parent_id"]) if r["parent_id"] is not None else None),
      "reply_count":int(rc),"created_at":r["created_at"],"edited_at":r["edited_at"],"files":files_of(c,r["id"]),"reactions":reacts(c,r["id"]),"mentions":mentions}
def channel_for_message(c,mid):
    r=c.execute("SELECT c.* FROM channels c JOIN messages m ON m.channel_id=c.id WHERE m.id=?",(mid,)).fetchone()
    if not r: fail(404,"message not found")
    return r
@routes.get("/api/channels/{id:[0-9]+}/messages")
async def history(request):
 c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"])); access(c,ch,U(request["user"]))
  try: limit=int(request.query.get("limit","50"))
  except: fail(400,"invalid limit")
  if limit<1 or limit>200: fail(400,"invalid limit")
  cur=request.query.get("cursor")
  if cur is not None:
   try: before=int(cur)
   except: fail(400,"invalid cursor")
   rows=c.execute("SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND id<? ORDER BY id DESC LIMIT ?",(ch["id"],before,limit+1)).fetchall()
  else:
   rows=c.execute("SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT ?",(ch["id"],limit+1)).fetchall()
  nxt=str(rows[limit-1]["id"]) if len(rows)>limit else None
  rows=rows[:limit]
  return web.json_response({"messages":[msg_obj(c,r) for r in rows],"next_cursor":nxt})
 finally:c.close()
def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith("/") or raw.startswith("//"):
            return None,None
        rest=raw[1:]
        if not rest or rest[0].isspace():
            return "",None
        parts=rest.split(None,1)
        return parts[0], (parts[1].strip() if len(parts)>1 else "")
    except Exception:
        return None,None
def resolve_mentions(c,ch,body,author):
    members=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM channel_members WHERE channel_id=?",(ch["id"],)).fetchall()]
    out=[]
    for m in re.finditer(r"(?<![A-Za-z0-9_])@([A-Za-z0-9][A-Za-z0-9_-]*)",body):
        token=m.group(1)
        ids=[]
        if token=="channel":
            ids=members
        elif token=="here":
            ids=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM online_users ORDER BY rowid").fetchall()]
        else:
            u=c.execute("SELECT id FROM users WHERE username=?",(token,)).fetchone()
            if u: ids=[int(u["id"])]
            else:
                g=c.execute("SELECT id FROM groups_tbl WHERE workspace_id=? AND handle=?",(ch["workspace_id"],token)).fetchone()
                if g:
                    ids=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],)).fetchall()]
        for x in ids:
            if x!=author and x in members and x not in out: out.append(x)
    return out

def side_effect_command(c,ch,who,cmd,text):
    if cmd=="topic":
        owner=c.execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()["owner_id"]
        if who!=owner and not is_ch_member(c,ch["id"],who): fail(403,"forbidden")
        if len(text)>250: fail(400,"topic too long")
        with tx(c):
            c.execute("UPDATE channels SET topic=? WHERE id=?",(text,ch["id"]))
            fresh=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            emit_event(c,ch["id"],"channel.updated",{"channel":channel_obj(fresh)})
        return {"message":None,"channel":channel_obj(fresh)}
    if cmd=="invite":
        if not re.fullmatch(r"@[A-Za-z0-9_]{1,64}",text or ""): fail(400,"invalid invite")
        u=c.execute("SELECT * FROM users WHERE username=?",(text[1:],)).fetchone()
        if not u or not role_of(c,ch["workspace_id"],u["id"]): fail(400,"invalid invite")
        existed=is_ch_member(c,ch["id"],u["id"])
        if not existed:
            with tx(c):
                c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],u["id"],now()))
                emit_event(c,ch["id"],"member.joined",{"user_id":int(u["id"]),"user":user_obj(u)})
        return {"message":None,"channel":channel_obj(ch),"invited_user":user_obj(u)}
    if cmd in ("archive","unarchive"):
        w=c.execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
        if who!=w["owner_id"]: fail(403,"forbidden")
        want=1 if cmd=="archive" else 0
        changed=int(ch["is_archived"])!=want
        with tx(c):
            c.execute("UPDATE channels SET is_archived=? WHERE id=?",(want,ch["id"]))
            fresh=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
            if changed: emit_event(c,ch["id"],"channel.archived" if want else "channel.unarchived",{"channel":channel_obj(fresh)})
        return {"message":None,"channel":channel_obj(fresh)}
    fail(400,"unknown command")
@routes.post("/api/channels/{id:[0-9]+}/messages")
async def post_message(request):
 b=await parse_body(request); body=b.get("body")
 if not isinstance(body,str): fail(400,"message body required")
 c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"])); cmd,text=command_of(body)
  if ch["is_archived"] and cmd!="unarchive": fail(423,"channel archived")
  access(c,ch,U(request["user"]),False)
  if cmd is not None:
   if cmd not in ("me","shrug","topic","invite","archive","unarchive"): fail(400,"unknown command")
   if cmd=="unarchive" or not ch["is_archived"]:
    if cmd in ("topic","invite","archive","unarchive"):
     return web.json_response(side_effect_command(c,ch,U(request["user"]),cmd,text),status=201)
   if cmd=="me" and not text: fail(400,"text required")
   if cmd=="shrug": body=(text+" " if text else "")+"¯\\_(ツ)_/¯"
   elif cmd=="me": body=body
  if not body.strip(): fail(400,"message body required")
  parent=b.get("parent_id")
  fids=b.get("file_ids")
  if fids is None: fids=[]
  if not isinstance(fids,list) or len(set(map(str,fids))) != len(fids): fail(400,"invalid file_ids")
  ids=[]
  for fid in fids:
   x=as_id(fid)
   if x is None or x in ids: fail(400,"invalid file_ids")
   ids.append(x)
  if ids:
   qs=",".join("?" for _ in ids)
   fs=c.execute("SELECT * FROM files WHERE id IN ("+qs+") ORDER BY id",ids).fetchall()
   if len(fs)!=len(ids) or any(x["uploader_id"]!=U(request["user"]) or x["message_id"] is not None for x in fs): fail(400,"invalid file_ids")
  if parent is not None:
   try: parent=int(parent)
   except: fail(400,"invalid parent")
   if not c.execute("SELECT 1 FROM messages WHERE id=? AND channel_id=? AND deleted=0",(parent,ch["id"])).fetchone(): fail(404,"parent not found")
  mentioned=resolve_mentions(c,ch,body,U(request["user"]))
  with tx(c):
   x=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)",(ch["id"],U(request["user"]),body,parent,now()))
   mid=x.lastrowid
   for mention_uid in mentioned:
    c.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_uid))
   for pos,fid in enumerate(ids): c.execute("UPDATE files SET message_id=?,pos=? WHERE id=? AND message_id IS NULL",(mid,pos,fid))
   r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
   eid=emit_event(c,ch["id"],"message.reply" if parent is not None else "message.created",{"message":msg_obj(c,r)})
   c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
   r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
  return web.json_response({"message":msg_obj(c,r)},status=201)
 finally:c.close()
@routes.patch("/api/messages/{id:[0-9]+}")
async def edit_message(request):
 b=await parse_body(request); body=b.get("body")
 if not isinstance(body,str) or not body.strip(): fail(400,"message body required")
 c=db()
 try:
  r=c.execute("SELECT * FROM messages WHERE id=?",(int(request.match_info["id"]),)).fetchone()
  if not r: fail(404,"message not found")
  ch=get_channel(c,r["channel_id"]); access(c,ch,U(request["user"]),True)
  if r["author_id"]!=U(request["user"]): fail(403,"forbidden")
  if r["deleted"]: fail(409,"message deleted")
  mentioned=resolve_mentions(c,ch,body,U(request["user"]))
  with tx(c):
   c.execute("DELETE FROM mentions WHERE message_id=?",(r["id"],))
   for mention_uid in mentioned:
    c.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(r["id"],mention_uid))
   c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(body,now(),r["id"]))
   fresh=c.execute("SELECT * FROM messages WHERE id=?",(r["id"],)).fetchone()
   emit_event(c,ch["id"],"message.updated",{"message":msg_obj(c,fresh)})
  return web.json_response({"message":msg_obj(c,c.execute("SELECT * FROM messages WHERE id=?",(r["id"],)).fetchone())})
 finally:c.close()
@routes.delete("/api/messages/{id:[0-9]+}")
async def delete_message(request):
 c=db()
 try:
  r=c.execute("SELECT * FROM messages WHERE id=?",(int(request.match_info["id"]),)).fetchone()
  if not r: fail(404,"message not found")
  ch=get_channel(c,r["channel_id"]); role=access(c,ch,U(request["user"]),True)
  if r["author_id"]!=U(request["user"]) and U(request["user"])!=c.execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()["owner_id"]: fail(403,"forbidden")
  if not r["deleted"]:
   with tx(c):
    c.execute("UPDATE messages SET deleted=1 WHERE id=?",(r["id"],))
    emit_event(c,ch["id"],"message.deleted",{"message_id":int(r["id"]),"parent_id":(int(r["parent_id"]) if r["parent_id"] is not None else None),"message":{"id":int(r["id"]),"channel_id":int(r["channel_id"]),"parent_id":(int(r["parent_id"]) if r["parent_id"] is not None else None)}})
  return web.json_response({"deleted":True})
 finally:c.close()
@routes.get("/api/messages/{id:[0-9]+}/replies")
async def replies(request):
 c=db()
 try:
  r=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(int(request.match_info["id"]),)).fetchone()
  if not r: fail(404,"message not found")
  ch=get_channel(c,r["channel_id"]); access(c,ch,U(request["user"]))
  rows=c.execute("SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id",(r["id"],)).fetchall()
  return web.json_response({"replies":[msg_obj(c,x) for x in rows],"next_cursor":None})
 finally:c.close()
@routes.post("/api/messages/{id:[0-9]+}/reactions")
async def add_reaction(request):
 b=await parse_body(request); emoji=b.get("emoji")
 if not isinstance(emoji,str) or not emoji: fail(400,"invalid emoji")
 c=db()
 try:
  r=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(int(request.match_info["id"]),)).fetchone()
  if not r: fail(404,"message not found")
  ch=get_channel(c,r["channel_id"]); access(c,ch,U(request["user"]),True)
  with tx(c):
   cur=c.execute("INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(r["id"],U(request["user"]),emoji))
   if cur.rowcount:
    rr=reacts(c,r["id"]); emit_event(c,r["channel_id"],"reaction.added",{"message_id":r["id"],"emoji":emoji,"user_id":U(request["user"]),"reactions":rr})
  return web.json_response({"reactions":reacts(c,r["id"])})
 finally:c.close()
@routes.delete("/api/messages/{id:[0-9]+}/reactions/{emoji}")
async def del_reaction(request):
 c=db()
 try:
  r=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(int(request.match_info["id"]),)).fetchone()
  if not r: fail(404,"message not found")
  ch=get_channel(c,r["channel_id"]); access(c,ch,U(request["user"]),True)
  with tx(c):
   em=unquote(request.match_info["emoji"])
   cur=c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(r["id"],U(request["user"]),em))
   if cur.rowcount:
    rr=reacts(c,r["id"]); emit_event(c,r["channel_id"],"reaction.removed",{"message_id":r["id"],"emoji":em,"user_id":U(request["user"]),"reactions":rr})
  return web.json_response({"reactions":reacts(c,r["id"])})
 finally:c.close()
@routes.get("/api/channels/{id:[0-9]+}/members")
async def channel_members(request):
 c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"])); access(c,ch,U(request["user"]))
  rows=c.execute("SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY m.rowid",(ch["id"],)).fetchall()
  return web.json_response({"members":[user_obj(x) for x in rows]})
 finally:c.close()
@routes.patch("/api/channels/{id:[0-9]+}")
async def patch_channel(request):
 b=await parse_body(request); c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"])); access(c,ch,U(request["user"]))
  if not isinstance(b.get("topic",""),str) or len(b.get("topic",""))>250: fail(400,"invalid topic")
  with tx(c): c.execute("UPDATE channels SET topic=? WHERE id=?",(b.get("topic",""),ch["id"]))
  return web.json_response({"channel":channel_obj(c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone())})
 finally:c.close()
@routes.post("/api/channels/{id:[0-9]+}/{action:archive|unarchive}")
async def archive(request):
 c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"])); w=c.execute("SELECT owner_id FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
  if U(request["user"])!=w["owner_id"]: fail(403,"forbidden")
  val=1 if request.match_info["action"]=="archive" else 0
  with tx(c): c.execute("UPDATE channels SET is_archived=? WHERE id=?",(val,ch["id"]))
  return web.json_response({"channel":channel_obj(c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone())})
 finally:c.close()

@routes.post("/api/dms")
async def create_dm(request):
 b=await parse_body(request); other=b.get("user_id")
 other=as_id(other)
 if other is None: fail(400,"invalid user_id")
 c=db()
 try:
  if other==U(request["user"]): fail(400,"cannot DM yourself")
  target=user_by_id(c,other)
  if not target: fail(404,"user not found")
  pair=sorted((U(request["user"]),other))
  wr=c.execute("SELECT m.workspace_id FROM members m JOIN members n ON n.workspace_id=m.workspace_id WHERE m.user_id=? AND n.user_id=? ORDER BY m.workspace_id LIMIT 1",(pair[0],pair[1])).fetchone()
  wid=int(wr["workspace_id"]) if wr else 0
  row=c.execute("""SELECT c.* FROM channels c
    JOIN channel_members a ON a.channel_id=c.id AND a.user_id=?
    JOIN channel_members b ON b.channel_id=c.id AND b.user_id=?
    WHERE c.is_dm=1 LIMIT 1""",(pair[0],pair[1])).fetchone()
  if row: return web.json_response({"channel_id":int(row["id"])})
  with tx(c):
   x=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"dm:%d:%d"%tuple(pair),1,1,"",0,U(request["user"]),now()))
   cid=x.lastrowid
   c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,pair[0],now()))
   c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,pair[1],now()))
  return web.json_response({"channel_id":int(cid)})
 finally:c.close()

@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave_channel(request):
 c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"])); access(c,ch,U(request["user"]))
  with tx(c): c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],U(request["user"])))
  return web.json_response({"channel":channel_obj(ch)})
 finally:c.close()

@routes.get("/api/channels/{id:[0-9]+}/pins")
async def list_pins(request):
 c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"])); access(c,ch,U(request["user"]))
  rows=c.execute("""SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id
                    WHERE p.channel_id=? AND m.deleted=0 ORDER BY p.id DESC""",(ch["id"],)).fetchall()
  pins=[]
  for r in rows:
   pins.append({"message":msg_obj(c,r),"pinned_by":int(r["pinned_by"]),"pinned_at":r["pinned_at"]})
  return web.json_response({"pins":pins,"next_cursor":None})
 finally:c.close()

@routes.post("/api/messages/{id:[0-9]+}/pin")
async def pin_message(request):
 c=db()
 try:
  r=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(int(request.match_info["id"]),)).fetchone()
  if not r: fail(404,"message not found")
  ch=get_channel(c,r["channel_id"]); access(c,ch,U(request["user"]))
  p=c.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
  if not p:
   with tx(c):
    c.execute("INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)",(r["id"],ch["id"],U(request["user"]),now()))
    p=c.execute("SELECT * FROM pins WHERE message_id=?",(r["id"],)).fetchone()
  return web.json_response({"pin":{"message_id":int(p["message_id"]),"pinned_by":int(p["pinned_by"]),"pinned_at":p["pinned_at"]}})
 finally:c.close()

@routes.delete("/api/messages/{id:[0-9]+}/pin")
async def unpin_message(request):
 c=db()
 try:
  r=c.execute("SELECT * FROM messages WHERE id=?",(int(request.match_info["id"]),)).fetchone()
  if not r: fail(404,"message not found")
  ch=get_channel(c,r["channel_id"]); access(c,ch,U(request["user"]))
  with tx(c): c.execute("DELETE FROM pins WHERE message_id=?",(r["id"],))
  return web.json_response({"unpinned":True})
 finally:c.close()

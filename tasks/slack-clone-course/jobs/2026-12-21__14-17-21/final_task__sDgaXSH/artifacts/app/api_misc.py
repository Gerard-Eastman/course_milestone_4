from aiohttp import web
import re
from core import db,tx,fail,parse_body,now,as_id,get_ws,get_channel,role_of,is_ch_member,user_obj,user_by_id
from api_messages import access,msg_obj
routes=web.RouteTableDef()
def uid(r): return int(r["user"]["id"])
def group_obj(c,r):
    ids=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],))]
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],"member_user_ids":ids}
@routes.get("/api/workspaces/{slug}/groups")
async def groups_get(request):
 c=db()
 try:
  w=get_ws(c,request.match_info["slug"])
  if not role_of(c,w["id"],uid(request)): fail(403,"forbidden")
  return web.json_response({"groups":[group_obj(c,x) for x in c.execute("SELECT * FROM groups_tbl WHERE workspace_id=? ORDER BY id",(w["id"],)).fetchall()]})
 finally:c.close()
@routes.post("/api/workspaces/{slug}/groups")
async def groups_post(request):
 b=await parse_body(request); c=db()
 try:
  w=get_ws(c,request.match_info["slug"])
  if not role_of(c,w["id"],uid(request)): fail(403,"forbidden")
  h=b.get("handle"); n=b.get("name",h); ids=b.get("user_ids",[])
  if not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here"): fail(400,"invalid handle")
  if not isinstance(n,str) or not n.strip() or len(n)>80 or not isinstance(ids,list): fail(400,"invalid group")
  ids2=[]
  for raw in ids:
   x=as_id(raw)
   if x is None or not user_by_id(c,x) or not role_of(c,w["id"],x): fail(400,"invalid users")
   if x not in ids2: ids2.append(x)
  try:
   with tx(c):
    x=c.execute("INSERT INTO groups_tbl(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)",(w["id"],h,n,uid(request))); gid=x.lastrowid
    for x in ids2:c.execute("INSERT OR IGNORE INTO group_members(group_id,user_id) VALUES(?,?)",(gid,x))
  except Exception as e:
   if "UNIQUE" in str(e): fail(409,"conflict")
   raise
  return web.json_response({"group":group_obj(c,c.execute("SELECT * FROM groups_tbl WHERE id=?",(gid,)).fetchone())},status=201)
 finally:c.close()
@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def groups_patch(request):
 b=await parse_body(request); c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); r=c.execute("SELECT * FROM groups_tbl WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
  if not r: fail(404,"group not found")
  if uid(request)!=r["creator_id"] and uid(request)!=w["owner_id"]: fail(403,"forbidden")
  if "name" in b and (not isinstance(b["name"],str) or not b["name"]): fail(400,"invalid name")
  with tx(c):
   if "name" in b:c.execute("UPDATE groups_tbl SET name=? WHERE id=?",(b["name"],r["id"]))
   if "user_ids" in b:
    if not isinstance(b["user_ids"],list): fail(400,"invalid users")
    ids=[]
    for raw in b["user_ids"]:
     x=as_id(raw)
     if x is None or not user_by_id(c,x) or not role_of(c,w["id"],x): fail(400,"invalid users")
     if x not in ids: ids.append(x)
    c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
    for x in ids:c.execute("INSERT OR IGNORE INTO group_members(group_id,user_id) VALUES(?,?)",(r["id"],x))
  return web.json_response({"group":group_obj(c,c.execute("SELECT * FROM groups_tbl WHERE id=?",(r["id"],)).fetchone())})
 finally:c.close()
@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def groups_delete(request):
 c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); r=c.execute("SELECT * FROM groups_tbl WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
  if not r:return web.json_response({"deleted":True})
  if uid(request)!=r["creator_id"] and uid(request)!=w["owner_id"]:fail(403,"forbidden")
  with tx(c):c.execute("DELETE FROM groups_tbl WHERE id=?",(r["id"],))
  return web.json_response({"deleted":True})
 finally:c.close()
def accessible(c,who):
 out=[]
 for ch in c.execute("SELECT * FROM channels WHERE is_dm=0").fetchall():
  try: access(c,ch,who);out.append(ch)
  except: pass
 return out
@routes.get("/api/search")
async def search(request):
 q=request.query.get("q",""); c=db()
 try:
  rows=[]
  for ch in accessible(c,uid(request)):
   for m in c.execute("SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND body LIKE ? ORDER BY id DESC",(ch["id"],"%"+q+"%")).fetchall(): rows.append(msg_obj(c,m))
  rows.sort(key=lambda x:x["id"],reverse=True)
  return web.json_response({"results":rows[:int(request.query.get("limit","50"))],"next_cursor":None})
 finally:c.close()
@routes.get("/api/channels/{id:[0-9]+}/read")
async def read_get(request):
 c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"]));access(c,ch,uid(request))
  r=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid(request),ch["id"])).fetchone()
  eid=int(r["last_read_event_id"]) if r else 0
  mc=c.execute("SELECT COUNT(*) n FROM mentions m JOIN messages x ON x.id=m.message_id WHERE m.user_id=? AND x.channel_id=? AND x.deleted=0 AND COALESCE(x.event_id,0)>?",(uid(request),ch["id"],eid)).fetchone()["n"]
  return web.json_response({"read_state":{"channel_id":ch["id"],"last_read_event_id":eid,"unread_count":0,"mention_count":int(mc)}})
 finally:c.close()
@routes.post("/api/channels/{id:[0-9]+}/read")
async def read_post(request):
 b=await parse_body(request); c=db()
 try:
  ch=get_channel(c,int(request.match_info["id"]));access(c,ch,uid(request)); eid=as_id(b.get("last_read_event_id"))
  if eid is None:fail(400,"invalid event")
  old=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid(request),ch["id"])).fetchone()
  eid=max(eid,int(old["last_read_event_id"]) if old else 0)
  with tx(c):c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(uid(request),ch["id"],eid))
  mc=c.execute("SELECT COUNT(*) n FROM mentions m JOIN messages x ON x.id=m.message_id WHERE m.user_id=? AND x.channel_id=? AND x.deleted=0 AND COALESCE(x.event_id,0)>?",(uid(request),ch["id"],eid)).fetchone()["n"]
  return web.json_response({"read_state":{"channel_id":ch["id"],"last_read_event_id":eid,"unread_count":0,"mention_count":int(mc)}})
 finally:c.close()

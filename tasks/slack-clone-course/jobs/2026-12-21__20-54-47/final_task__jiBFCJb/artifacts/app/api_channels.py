import re
from aiohttp import web
from core import getdb,tx,fail,now,as_id,channel_obj,get_ws,get_channel,role_of,is_ch_member,not_archived,emit,user_obj,can_access,need_access
routes=web.RouteTableDef()
async def body(req):
 import json
 try: x=json.loads((await req.read() or b"{}").decode())
 except Exception: fail(400,"invalid JSON")
 if not isinstance(x,dict): fail(400,"body must be an object")
 return x
@routes.post("/api/workspaces/{slug}/channels")
async def create(request):
 b=await body(request); c=getdb(); w=get_ws(c,request.match_info["slug"]); role=role_of(c,w["id"],request["user"]["id"])
 if role not in ("owner","admin","member"): fail(403,"forbidden")
 name=b.get("name"); private=b.get("is_private",False); topic=b.get("topic","")
 if private is True and role not in ("owner","admin"): fail(403,"forbidden")
 if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name): fail(400,"invalid name")
 if private is None: private=False
 if topic is None: topic=""
 if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,"invalid channel")
 if private and role not in ("owner","admin"): fail(403,"forbidden")
 with tx() as c:
  try: c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(w["id"],name,int(private),0,topic,0,request["user"]["id"],now()))
  except Exception as e:
   if "UNIQUE" in str(e): fail(409,"channel exists")
   raise
  cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,request["user"]["id"],now())); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
 return web.json_response({"channel":channel_obj(ch)},status=201)
@routes.post("/api/channels/{id:[0-9]+}/join")
async def join(request):
 c=getdb(); ch=not_archived(get_channel(c,as_id(request.match_info["id"]))); uid=request["user"]["id"]; role=role_of(c,ch["workspace_id"],uid)
 if ch["is_private"]:
  if is_ch_member(c,ch["id"],uid): return web.json_response({"channel":channel_obj(ch)})
  fail(403,"forbidden")
 if role is None:
  w=c.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
  if not w or w["join_mode"]!="open": fail(403,"forbidden")
  role="member"
 if role=="guest": fail(403,"forbidden")
 with tx() as c:
  if role_of(c,ch["workspace_id"],uid) is None:
   c.execute("INSERT INTO members VALUES(?,?,?,?)",(ch["workspace_id"],uid,"member",now()))
  existed=is_ch_member(c,ch["id"],uid)
  if not existed:
   c.execute("INSERT INTO channel_members VALUES(?,?,?)",(ch["id"],uid,now()))
   u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
   emit(c,ch["id"],"member.joined",{"user_id":uid,"user":user_obj(u)})
 return web.json_response({"channel":channel_obj(ch)})

@routes.patch("/api/channels/{id:[0-9]+}")
async def patch_channel(request):
 c=getdb(); ch=not_archived(get_channel(c,as_id(request.match_info["id"]))); uid=request["user"]["id"]
 if not (is_ch_member(c,ch["id"],uid) or role_of(c,ch["workspace_id"],uid)=="owner"): fail(403,"forbidden")
 b=await body(request)
 if "topic" in b and (b["topic"] is None or not isinstance(b["topic"],str) or len(b["topic"])>250): fail(400,"invalid topic")
 with tx() as c:
  if "topic" in b: c.execute("UPDATE channels SET topic=? WHERE id=?",(b["topic"],ch["id"]))
  ch=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
  emit(c,ch["id"],"channel.updated",{"channel":channel_obj(ch)})
 return web.json_response({"channel":channel_obj(ch)})

@routes.post("/api/channels/{id:[0-9]+}/leave")
async def leave(request):
 c=getdb(); ch=get_channel(c,as_id(request.match_info["id"])); uid=request["user"]["id"]
 from core import can_reach
 if not can_reach(ch,uid,c): fail(404,"channel not found")
 with tx() as c:
  removed=c.execute("DELETE FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],uid)).rowcount
  if removed:
   u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
   emit(c,ch["id"],"member.left",{"user_id":uid,"user":user_obj(u)})
 return web.json_response({"channel":channel_obj(ch)})

@routes.get("/api/channels/{id:[0-9]+}/members")
async def channel_members(request):
 c=getdb(); ch=get_channel(c,as_id(request.match_info["id"]))
 if not can_access(c,ch["id"],request["user"]["id"]): fail(403,"forbidden")
 rows=c.execute("SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=? ORDER BY u.id",(ch["id"],))
 return web.json_response({"members":[user_obj(x) for x in rows]})

@routes.post("/api/channels/{id:[0-9]+}/archive")
async def archive(request):
 c=getdb(); ch=get_channel(c,as_id(request.match_info["id"]))
 if role_of(c,ch["workspace_id"],request["user"]["id"])!="owner": fail(403,"forbidden")
 with tx() as c:
  changed=not ch["is_archived"]
  if changed: c.execute("UPDATE channels SET is_archived=1 WHERE id=?",(ch["id"],))
  ch=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
  if changed: emit(c,ch["id"],"channel.archived",{"channel":channel_obj(ch)})
 return web.json_response({"channel":channel_obj(ch)})

@routes.post("/api/channels/{id:[0-9]+}/unarchive")
async def unarchive(request):
 c=getdb(); ch=get_channel(c,as_id(request.match_info["id"]))
 if role_of(c,ch["workspace_id"],request["user"]["id"])!="owner": fail(403,"forbidden")
 with tx() as c:
  changed=bool(ch["is_archived"])
  if changed: c.execute("UPDATE channels SET is_archived=0 WHERE id=?",(ch["id"],))
  ch=c.execute("SELECT * FROM channels WHERE id=?",(ch["id"],)).fetchone()
  if changed: emit(c,ch["id"],"channel.unarchived",{"channel":channel_obj(ch)})
 return web.json_response({"channel":channel_obj(ch)})

@routes.get("/api/channels/{id:[0-9]+}/read")
async def get_read(request):
 c=getdb(); ch=get_channel(c,as_id(request.match_info["id"])); need_access(c,ch["id"],request["user"]["id"])
 from core import read_state
 return web.json_response({"read_state":read_state(c,request["user"]["id"],ch["id"])})

@routes.post("/api/channels/{id:[0-9]+}/read")
async def post_read(request):
 c=getdb(); ch=get_channel(c,as_id(request.match_info["id"])); need_access(c,ch["id"],request["user"]["id"])
 import json
 try:b=json.loads((await request.read() or b"{}").decode())
 except:fail(400,"invalid JSON")
 n=b.get("last_read_event_id")
 if not isinstance(n,int) or isinstance(n,bool) or n<0:fail(400,"invalid read state")
 old=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(request["user"]["id"],ch["id"])).fetchone()
 v=max(n,int(old["last_read_event_id"]) if old else 0)
 with tx() as c:c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id",(request["user"]["id"],ch["id"],v))
 from core import read_state
 return web.json_response({"read_state":read_state(c,request["user"]["id"],ch["id"])})

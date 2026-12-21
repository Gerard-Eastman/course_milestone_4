from aiohttp import web
import re, sqlite3
from core import db,tx,fail,parse_body,now,as_id,user_obj,ws_obj,channel_obj,get_ws,get_channel,role_of,member_obj,is_ch_member
routes=web.RouteTableDef()
def uid(r): return r["user"]["id"]
@routes.post("/api/workspaces")
async def create(request):
 b=await parse_body(request); slug=b.get("slug"); name=b.get("name"); mode=b.get("join_mode") or "open"
 if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug) or not isinstance(name,str) or not name.strip() or mode not in ("open","invite_only"): fail(400,"invalid workspace")
 c=db()
 try:
  with tx(c):
   x=c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid(request),mode,now())); wid=x.lastrowid
   c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,uid(request),"owner",now()))
   x=c.execute("INSERT INTO channels(workspace_id,name,is_private,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?)",(wid,"general",0,"",0,uid(request),now())); cid=x.lastrowid
   c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid(request),now()))
  return web.json_response({"workspace":ws_obj(c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()),"general_channel":channel_obj(get_channel(c,cid))},status=201)
 except sqlite3.IntegrityError: fail(409,"conflict")
 finally:c.close()
@routes.get("/api/workspaces")
async def listing(request):
 c=db()
 try:
  rows=c.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(uid(request),)).fetchall()
  return web.json_response({"workspaces":[ws_obj(x) for x in rows]})
 finally:c.close()
@routes.get("/api/workspaces/{slug}/members")
async def members(request):
 c=db()
 try:
  w=get_ws(c,request.match_info["slug"])
  if not role_of(c,w["id"],uid(request)): fail(403,"forbidden")
  rows=c.execute("SELECT user_id,role FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],)).fetchall()
  return web.json_response({"members":[member_obj(c,w["id"],x["user_id"],x["role"]) for x in rows]})
 finally:c.close()
@routes.patch("/api/workspaces/{slug}")
async def patch_ws(request):
 b=await parse_body(request); c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); r=role_of(c,w["id"],uid(request))
  if r not in ("owner","admin"): fail(403,"forbidden")
  fields=[]; vals=[]
  if "name" in b:
   if not isinstance(b["name"],str) or not b["name"].strip(): fail(400,"invalid name")
   fields.append("name=?"); vals.append(b["name"])
  if "join_mode" in b:
   if b["join_mode"] not in ("open","invite_only"): fail(400,"invalid join_mode")
   fields.append("join_mode=?"); vals.append(b["join_mode"])
  if fields:
   with tx(c): c.execute("UPDATE workspaces SET "+",".join(fields)+" WHERE id=?",(*vals,w["id"]))
  return web.json_response({"workspace":ws_obj(c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone())})
 finally:c.close()
@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patch_member(request):
 b=await parse_body(request); target=as_id(request.match_info["user_id"]); c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); r=role_of(c,w["id"],uid(request))
  if r not in ("owner","admin"): fail(403,"forbidden")
  role=b.get("role")
  if role not in ("admin","member","guest"): fail(400,"invalid role")
  if target is None or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone(): fail(404,"member not found")
  if target==w["owner_id"]: fail(403,"owner")
  target_row=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone()
  if r=="admin" and target_row["role"]=="admin" and target != uid(request): fail(403,"forbidden")
  with tx(c): c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],target))
  return web.json_response({"member":member_obj(c,w["id"],target,role)})
 finally:c.close()
@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(request):
 b=await parse_body(request); c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); r=role_of(c,w["id"],uid(request))
  if r not in ("owner","admin","member"): fail(403,"forbidden")
  name=b.get("name"); priv=b.get("is_private",False); topic=b.get("topic","")
  if priv is True and r not in ("owner","admin"): fail(403,"forbidden")
  if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name) or not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,"invalid channel")
  if priv and r not in ("owner","admin"): fail(403,"forbidden")
  with tx(c):
   x=c.execute("INSERT INTO channels(workspace_id,name,is_private,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?)",(w["id"],name,int(priv),topic,0,uid(request),now())); cid=x.lastrowid
   c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid(request),now()))
  return web.json_response({"channel":channel_obj(get_channel(c,cid))},status=201)
 except sqlite3.IntegrityError: fail(409,"conflict")
 finally:c.close()
@routes.post("/api/channels/{id:[0-9]+}/join")
async def join(request):
 cid=int(request.match_info["id"]); c=db()
 try:
  ch=get_channel(c,cid)
  if ch["is_archived"]: fail(423,"channel archived")
  uid0=uid(request)
  if ch["is_private"]:
   if is_ch_member(c,cid,uid0):
    return web.json_response({"channel":channel_obj(ch)})
   fail(403,"forbidden")
  wrow=c.execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
  r=role_of(c,ch["workspace_id"],uid0)
  if not r:
   if wrow["join_mode"]!="open": fail(403,"forbidden")
   with tx(c):
    c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(ch["workspace_id"],uid0,"member",now()))
   r="member"
  if r=="guest": fail(403,"forbidden")
  if not is_ch_member(c,cid,uid0):
   with tx(c):
    c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid0,now()))
  return web.json_response({"channel":channel_obj(ch)})
 finally:c.close()
import time, datetime, secrets
from core import invitation_obj, is_int, user_by_id
@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer(request):
 b=await parse_body(request); c=db()
 try:
  w=get_ws(c,request.match_info["slug"])
  if uid(request)!=w["owner_id"]: fail(403,"forbidden")
  target=as_id(b.get("new_owner_id"))
  if target is None: fail(400,"invalid target")
  x=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone()
  if not x or x["role"]!="admin": fail(400,"target must be admin")
  with tx(c):
   c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],w["owner_id"]))
   c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],target))
   c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(target,w["id"]))
  nw=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()
  return web.json_response({"workspace":ws_obj(nw),"member":member_obj(c,w["id"],target,"owner")})
 finally:c.close()
def active_inv(r):
 if r["revoked"] or r["uses"]>=r["max_uses"]: return False
 if r["expires_at"] is None: return True
 try:
  return datetime.datetime.fromisoformat(r["expires_at"].replace("Z","+00:00")).timestamp()>time.time()
 except Exception:
  return False
@routes.post("/api/workspaces/{slug}/invitations")
async def create_inv(request):
 b=await parse_body(request); c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); rr=role_of(c,w["id"],uid(request))
  if rr not in ("owner","admin"): fail(403,"forbidden")
  for k in ("max_uses","expires_in_seconds"):
   if k in b and b[k] is not None and (not is_int(b[k]) or (k=="max_uses" and b[k]<1)): fail(400,"invalid invitation")
  iid=as_id(b.get("invited_user_id")) if b.get("invited_user_id") is not None else None
  if b.get("invited_user_id") is not None and iid is None: fail(400,"invalid target")
  if "invited_username" in b and b["invited_username"] is not None and not isinstance(b["invited_username"],str): fail(400,"invalid target")
  byid=user_by_id(c,iid) if iid is not None else None
  byname=c.execute("SELECT * FROM users WHERE username=?",(b["invited_username"],)).fetchone() if isinstance(b.get("invited_username"),str) else None
  if iid is not None and not byid or ("invited_username" in b and b.get("invited_username") is not None and not byname): fail(404,"target not found")
  if iid is not None and byname is not None and byname["id"]!=iid: fail(400,"targets differ")
  target=iid if iid is not None else (byname["id"] if byname else None)
  created=now(); exp=None
  if b.get("expires_in_seconds") is not None:
   exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=b["expires_in_seconds"])).isoformat(timespec="milliseconds").replace("+00:00","Z")
  code=secrets.token_hex(8); mx=b.get("max_uses") or 1
  if target is not None: mx=1
  with tx(c): c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,revoked,created_at) VALUES(?,?,?,?,?,?,?,?,?)",(code,w["id"],uid(request),target,mx,0,exp,0,created))
  return web.json_response({"invitation":invitation_obj(c.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone())},status=201)
 finally:c.close()
@routes.get("/api/workspaces/{slug}/invitations")
async def list_inv(request):
 c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); rr=role_of(c,w["id"],uid(request))
  if rr not in ("owner","admin"): fail(403,"forbidden")
  rows=c.execute("SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at",(w["id"],)).fetchall()
  return web.json_response({"invitations":[invitation_obj(x) for x in rows if active_inv(x)]})
 finally:c.close()
@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke(request):
 c=db()
 try:
  w=get_ws(c,request.match_info["slug"]); rr=role_of(c,w["id"],uid(request))
  if rr not in ("owner","admin"): fail(403,"forbidden")
  x=c.execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(request.match_info["code"],w["id"])).fetchone()
  if not x: fail(404,"invitation not found")
  with tx(c): c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(x["code"],))
  return web.json_response({"deleted":True})
 finally:c.close()
@routes.post("/api/invitations/{code}/accept")
async def accept(request):
 c=db()
 try:
  x=c.execute("SELECT * FROM invitations WHERE code=?",(request.match_info["code"],)).fetchone()
  if not x or not active_inv(x): fail(404,"invitation not found")
  if x["invited_user_id"] is not None and x["invited_user_id"]!=uid(request): fail(403,"forbidden")
  w=c.execute("SELECT * FROM workspaces WHERE id=?",(x["workspace_id"],)).fetchone()
  old=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid(request))).fetchone()
  if old:
   return web.json_response({"workspace":ws_obj(w),"member":member_obj(c,w["id"],uid(request),old["role"])})
  with tx(c):
   cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0",(x["code"],))
   if cur.rowcount!=1: fail(404,"invitation not found")
   c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid(request),"member",now()))
  return web.json_response({"workspace":ws_obj(w),"member":member_obj(c,w["id"],uid(request),"member")})
 finally:c.close()
@routes.get("/api/workspaces/{slug}")
async def detail(request):
 c=db()
 try:
  w=get_ws(c,request.match_info["slug"])
  if not role_of(c,w["id"],uid(request)): fail(403,"forbidden")
  include=request.query.get("include_archived") in ("1","true")
  rows=c.execute("SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)",(w["id"],int(include))).fetchall()
  chans=[]
  for ch in rows:
   if not ch["is_private"] or is_ch_member(c,ch["id"],uid(request)): chans.append(channel_obj(ch))
  states=[]
  for ch in rows:
   if any(x["id"]==ch["id"] for x in chans):
    z=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid(request),ch["id"])).fetchone()
    states.append({"channel_id":int(ch["id"]),"last_read_event_id":int(z["last_read_event_id"]) if z else 0,"unread_count":0,"mention_count":0})
  return web.json_response({"workspace":ws_obj(w),"channels":chans,"read_state":states})
 finally:c.close()

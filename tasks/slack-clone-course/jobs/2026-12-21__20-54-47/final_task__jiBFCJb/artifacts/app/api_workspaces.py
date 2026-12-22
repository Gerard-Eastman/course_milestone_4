import re, secrets
from aiohttp import web
from core import getdb,tx,fail,now,as_id,parse_body,user_obj,ws_obj,channel_obj,get_ws,role_of,member_obj,invitation_obj
routes=web.RouteTableDef()
async def jsonbody(req):
    import json
    try:
        raw=await req.read(); x=json.loads(raw.decode() if raw else "{}")
    except Exception: fail(400,"invalid JSON")
    if not isinstance(x,dict): fail(400,"body must be an object")
    return x
def admin(c,w,u): 
    if role_of(c,w,u) not in ("owner","admin"): fail(403,"forbidden")
@routes.post("/api/workspaces")
async def create(request):
    b=await jsonbody(request); slug=b.get("slug"); name=b.get("name"); jm=b.get("join_mode") or "open"; uid=request["user"]["id"]
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug): fail(400,"invalid slug")
    if not isinstance(name,str) or not name.strip(): fail(400,"invalid name")
    if jm not in ("open","invite_only"): fail(400,"invalid join_mode")
    with tx() as c:
        try:
            c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,jm,now()))
        except Exception as e:
            if "UNIQUE" in str(e): fail(409,"workspace exists")
            raise
        wid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; t=now()
        c.execute("INSERT INTO members VALUES(?,?,?,?)",(wid,uid,"owner",t))
        c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"general",0,0,"",0,uid,t))
        cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; c.execute("INSERT INTO channel_members VALUES(?,?,?)",(cid,uid,t))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone(); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return web.json_response({"workspace":ws_obj(w),"general_channel":channel_obj(ch)},status=201)
@routes.get("/api/workspaces")
async def listing(request):
    c=getdb(); rows=c.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(request["user"]["id"],))
    return web.json_response({"workspaces":[ws_obj(x) for x in rows]})
@routes.get("/api/workspaces/{slug}/members")
async def members(request):
    c=getdb(); w=get_ws(c,request.match_info["slug"])
    if not role_of(c,w["id"],request["user"]["id"]): fail(403,"forbidden")
    return web.json_response({"members":[member_obj(c,w["id"],x["user_id"]) for x in c.execute("SELECT user_id FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],))]})
@routes.patch("/api/workspaces/{slug}")
async def patch(request):
    b=await jsonbody(request); c=getdb(); w=get_ws(c,request.match_info["slug"]); admin(c,w["id"],request["user"]["id"])
    if "name" in b and (not isinstance(b["name"],str) or not b["name"].strip()): fail(400,"invalid name")
    if "join_mode" in b and b["join_mode"] not in ("open","invite_only"): fail(400,"invalid join_mode")
    with tx() as c:
        if "name" in b: c.execute("UPDATE workspaces SET name=? WHERE id=?",(b["name"],w["id"]))
        if "join_mode" in b: c.execute("UPDATE workspaces SET join_mode=? WHERE id=?",(b["join_mode"],w["id"]))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()
    return web.json_response({"workspace":ws_obj(w)})
@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patchmember(request):
    b=await jsonbody(request)
    c=getdb()
    w=get_ws(c,request.match_info["slug"])
    caller_role=role_of(c,w["id"],request["user"]["id"])
    if caller_role not in ("owner","admin"):
        fail(403,"forbidden")
    if not isinstance(b.get("role"),str) or b["role"] not in ("admin","member","guest"):
        fail(400,"invalid role")
    uid=as_id(request.match_info["user_id"])
    if uid is None:
        fail(404,"member not found")
    target_role=role_of(c,w["id"],uid)
    if not target_role:
        fail(404,"member not found")
    if target_role=="owner":
        fail(403,"cannot modify owner")
    if caller_role=="admin" and target_role=="admin" and uid != request["user"]["id"]:
        fail(403,"cannot modify admin")
    with tx() as c:
        c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(b["role"],w["id"],uid))
    return web.json_response({"member":member_obj(c,w["id"],uid)})

@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer(request):
    b=await jsonbody(request); c=getdb(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"])!="owner": fail(403,"forbidden")
    uid=as_id(b.get("new_owner_id"))
    if uid is None or role_of(c,w["id"],uid)!="admin": fail(400,"target must be admin")
    with tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],request["user"]["id"]))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],uid))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(uid,w["id"]))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()
    return web.json_response({"workspace":ws_obj(w),"member":member_obj(c,w["id"],uid)})

@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    b=await jsonbody(request); c=getdb(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"]) not in ("owner","admin"): fail(403,"forbidden")
    for k in ("max_uses","expires_in_seconds"):
        if k in b and b[k] is not None and (not isinstance(b[k],int) or isinstance(b[k],bool) or (k=="max_uses" and b[k]<1)):
            fail(400,"invalid invitation")
    iid=as_id(b.get("invited_user_id")) if b.get("invited_user_id") is not None else None
    if b.get("invited_user_id") is not None and iid is None: fail(400,"invalid invited user")
    byname=b.get("invited_username")
    if byname is not None and not isinstance(byname,str): fail(400,"invalid invited username")
    ui=c.execute("SELECT * FROM users WHERE id=?",(iid,)).fetchone() if iid else None
    un=c.execute("SELECT * FROM users WHERE username=?",(byname,)).fetchone() if byname is not None else None
    if (iid and not ui) or (byname is not None and not un): fail(404,"user not found")
    if iid and byname is not None and ui["id"]!=un["id"]: fail(400,"different users")
    target=iid or (un["id"] if un else None); import time
    created=now(); exp=None
    if b.get("expires_in_seconds") is not None: exp=str(time.time()+b["expires_in_seconds"])
    code=secrets.token_hex(8); maxuses=b.get("max_uses") or 1
    if target: maxuses=1
    with tx() as c:
        c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,w["id"],request["user"]["id"],target,maxuses,0,exp,created))
        r=c.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone()
    return web.json_response({"invitation":invitation_obj(r)},status=201)

@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    c=getdb(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"]) not in ("owner","admin"): fail(403,"forbidden")
    import time
    rows=c.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR CAST(expires_at AS REAL)>?) ORDER BY created_at",(w["id"],time.time()))
    return web.json_response({"invitations":[invitation_obj(x) for x in rows]})

@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke(request):
    c=getdb(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"]) not in ("owner","admin"): fail(403,"forbidden")
    r=c.execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(request.match_info["code"],w["id"]))
    if not r.fetchone(): fail(404,"invitation not found")
    with tx() as c: c.execute("UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=?",(request.match_info["code"],w["id"]))
    return web.json_response({"deleted":True})

@routes.post("/api/invitations/{code}/accept")
async def accept(request):
    c=getdb(); import time
    r=c.execute("SELECT * FROM invitations WHERE code=?",(request.match_info["code"],)).fetchone()
    if not r or r["revoked"] or r["uses"]>=r["max_uses"] or (r["expires_at"] is not None and float(r["expires_at"])<=time.time()): fail(404,"invitation not found")
    uid=request["user"]["id"]
    if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: fail(403,"invitation targeted")
    with tx() as c:
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
        existing=role_of(c,w["id"],uid)
        if not existing:
            changed=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses",(r["code"],)).rowcount
            if not changed: fail(404,"invitation not found")
            c.execute("INSERT OR IGNORE INTO members VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
        m=member_obj(c,w["id"],uid)
    return web.json_response({"workspace":ws_obj(w),"member":m})

@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
 c=getdb(); w=get_ws(c,request.match_info["slug"]); uid=request["user"]["id"]; role=role_of(c,w["id"],uid)
 if not role and w["join_mode"]=="invite_only": fail(403,"forbidden")
 include_private=str(request.query.get("include_private","")).lower() in ("1","true") and role in ("owner","admin")
 include_archived=str(request.query.get("include_archived","")).lower() in ("1","true")
 q="SELECT * FROM channels WHERE workspace_id=? AND is_dm=0"
 args=[w["id"]]
 if not include_archived: q+=" AND is_archived=0"
 q+=" ORDER BY id"
 chans=[]
 for ch in c.execute(q,args):
  if ch["is_private"] and not (include_private or c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],uid)).fetchone()): continue
  if not ch["is_private"] and not include_archived and not role: pass
  chans.append(channel_obj(ch))
 from core import read_state
 return web.json_response({"workspace":ws_obj(w),"channels":chans,
                           "read_state":[read_state(c,uid,x["id"]) for x in c.execute(q,args)
                                         if (not x["is_private"] or include_private or c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(x["id"],uid)).fetchone())]})

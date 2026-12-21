import re
import secrets
from datetime import datetime, timezone, timedelta
from aiohttp import web
from core import db, tx, fail, parse_body, now, as_id, user_obj, ws_obj, channel_obj, role_of, user_by_id

routes = web.RouteTableDef()

def member_obj(c, workspace_id, user_id):
    r = c.execute("SELECT m.role,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?", (workspace_id,user_id)).fetchone()
    if not r:
        return None
    u = user_obj(r)
    return {"user_id": int(r["id"]), "role": r["role"], "username": r["username"], "display_name": r["display_name"], "user": u}

def get_ws(c, slug):
    r = c.execute("SELECT * FROM workspaces WHERE slug=?", (slug,)).fetchone()
    if not r: fail(404, "workspace not found")
    return r

def require_ws(c, ws, uid, admin=False):
    role = role_of(c, ws["id"], uid)
    if not role: fail(403, "not a member")
    if admin and role not in ("owner","admin"): fail(403, "forbidden")
    return role

@routes.post("/api/workspaces")
async def create_workspace(request):
    b = await parse_body(request)
    slug, name = b.get("slug"), b.get("name")
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug): fail(400,"invalid slug")
    if not isinstance(name,str) or not name.strip(): fail(400,"invalid name")
    jm = b.get("join_mode","open")
    if jm is None: jm="open"
    if jm not in ("open","invite_only"): fail(400,"invalid join_mode")
    uid=request["user"]["id"]; c=db()
    with tx(c):
        t=now()
        wid=c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,jm,t)).lastrowid
        c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,uid,"owner",t))
        cid=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"general",0,0,"",0,uid,t)).lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone(); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone(); c.close()
    return web.json_response({"workspace":ws_obj(w),"general_channel":channel_obj(ch)},status=201)

@routes.get("/api/workspaces")
async def list_workspaces(request):
    c=db(); rows=c.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(request["user"]["id"],)).fetchall(); c.close()
    return web.json_response({"workspaces":[ws_obj(x) for x in rows]})

@routes.get("/api/workspaces/{slug}/members")
async def list_members(request):
    c=db(); w=get_ws(c,request.match_info["slug"]); require_ws(c,w,request["user"]["id"]); rows=c.execute("SELECT user_id FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],)).fetchall(); out=[member_obj(c,w["id"],x["user_id"]) for x in rows]; c.close()
    return web.json_response({"members":out})

@routes.patch("/api/workspaces/{slug}")
async def patch_workspace(request):
    b=await parse_body(request); c=db(); w=get_ws(c,request.match_info["slug"]); require_ws(c,w,request["user"]["id"],True)
    if "name" in b and (not isinstance(b["name"],str) or not b["name"].strip()): c.close(); fail(400,"invalid name")
    if "join_mode" in b and b["join_mode"] not in ("open","invite_only"): c.close(); fail(400,"invalid join_mode")
    with tx(c):
        if "name" in b: c.execute("UPDATE workspaces SET name=? WHERE id=?",(b["name"],w["id"]))
        if "join_mode" in b: c.execute("UPDATE workspaces SET join_mode=? WHERE id=?",(b["join_mode"],w["id"]))
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone(); c.close(); return web.json_response({"workspace":ws_obj(w)})

@routes.patch("/api/workspaces/{slug}/members/{user_id:[0-9]+}")
async def patch_member(request):
    b=await parse_body(request); role=b.get("role"); c=db(); w=get_ws(c,request.match_info["slug"]); actor=role_of(c,w["id"],request["user"]["id"])
    if actor not in ("owner","admin"): c.close(); fail(403,"forbidden")
    if role not in ("admin","member","guest"): c.close(); fail(400,"invalid role")
    uid=as_id(request.match_info["user_id"])
    target=role_of(c,w["id"],uid) if uid is not None else None
    if not target: c.close(); fail(404,"member not found")
    if target=="owner": c.close(); fail(403,"cannot change owner")
    if actor=="admin" and target=="admin" and uid != request["user"]["id"]:
        c.close(); fail(403,"cannot change admin")
    with tx(c): c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],uid))
    out=member_obj(c,w["id"],uid); c.close(); return web.json_response({"member":out})

@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(request):
    b=await parse_body(request); c=db(); w=get_ws(c,request.match_info["slug"]); role=require_ws(c,w,request["user"]["id"])
    name=b.get("name"); private=b.get("is_private",False); topic=b.get("topic","")
    if private is None: private=False
    if topic is None: topic=""
    if role=="guest" or (private and role not in ("owner","admin")): c.close(); fail(403,"forbidden")
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name): c.close(); fail(400,"invalid name")
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: c.close(); fail(400,"invalid channel")
    t=now()
    with tx(c):
        cid=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(w["id"],name,int(private),0,topic,0,request["user"]["id"],t)).lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,request["user"]["id"],t))
    ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone(); c.close(); return web.json_response({"channel":channel_obj(ch)},status=201)

def invitation_obj(r):
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),
            "expires_at":r["expires_at"],"invited_user_id":int(r["invited_user_id"]) if r["invited_user_id"] is not None else None,
            "created_by":int(r["created_by"]),"created_at":r["created_at"]}

def active_inv(r):
    if r["revoked"] or r["uses"] >= r["max_uses"]:
        return False
    if r["expires_at"] is None:
        return True
    try:
        exp = datetime.fromisoformat(r["expires_at"].replace("Z","+00:00"))
        return exp > datetime.now(timezone.utc)
    except Exception:
        return False

@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer_ownership(request):
    b=await parse_body(request); c=db(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"])!="owner": c.close(); fail(403,"forbidden")
    uid=as_id(b.get("new_owner_id"))
    if uid is None or role_of(c,w["id"],uid)!="admin": c.close(); fail(400,"target must be admin")
    with tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],request["user"]["id"]))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],uid))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(uid,w["id"]))
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone(); m=member_obj(c,w["id"],uid); c.close()
    return web.json_response({"workspace":ws_obj(w),"member":m})

@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    b=await parse_body(request); c=db(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"]) not in ("owner","admin"): c.close(); fail(403,"forbidden")
    mi=b.get("max_uses"); ex=b.get("expires_in_seconds"); iid=b.get("invited_user_id"); un=b.get("invited_username")
    if mi is not None and (not isinstance(mi,int) or isinstance(mi,bool) or mi<1): c.close(); fail(400,"invalid max_uses")
    if ex is not None and (not isinstance(ex,int) or isinstance(ex,bool)): c.close(); fail(400,"invalid expiration")
    if iid is not None and as_id(iid) is None: c.close(); fail(400,"invalid user")
    if un is not None and not isinstance(un,str): c.close(); fail(400,"invalid username")
    byid= user_by_id(c,as_id(iid)) if iid is not None else None
    byname= c.execute("SELECT * FROM users WHERE username=?",(un,)).fetchone() if un is not None else None
    if iid is not None and not byid: c.close(); fail(404,"user not found")
    if un is not None and not byname: c.close(); fail(404,"user not found")
    if byid and byname and byid["id"]!=byname["id"]: c.close(); fail(400,"different users")
    target=int(byid["id"]) if byid else (int(byname["id"]) if byname else None)
    created=now()
    expires=(datetime.now(timezone.utc)+timedelta(seconds=ex)).isoformat(timespec="milliseconds").replace("+00:00","Z") if ex is not None else None
    code=secrets.token_hex(8); maxuses=1 if target is not None else (mi if mi is not None else 1)
    with tx(c): c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,w["id"],request["user"]["id"],target,maxuses,0,expires,created))
    r=c.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone(); c.close()
    return web.json_response({"invitation":invitation_obj(r)},status=201)

@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    c=db(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"]) not in ("owner","admin"): c.close(); fail(403,"forbidden")
    rows=[r for r in c.execute("SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at",(w["id"],)) if active_inv(r)]
    c.close(); return web.json_response({"invitations":[invitation_obj(r) for r in rows]})

@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_invitation(request):
    c=db(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],request["user"]["id"]) not in ("owner","admin"): c.close(); fail(403,"forbidden")
    r=c.execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(request.match_info["code"],w["id"])).fetchone()
    if not r: c.close(); fail(404,"invitation not found")
    with tx(c): c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(r["code"],))
    c.close(); return web.json_response({"deleted":True})

@routes.post("/api/invitations/{code}/accept")
async def accept_invitation(request):
    c=db(); r=c.execute("SELECT * FROM invitations WHERE code=?",(request.match_info["code"],)).fetchone()
    if not r or not active_inv(r): c.close(); fail(404,"invitation not found")
    uid=request["user"]["id"]
    if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: c.close(); fail(403,"forbidden")
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
    existing=role_of(c,w["id"],uid)
    if existing:
        result={"workspace":ws_obj(w),"member":member_obj(c,w["id"],uid)}
        c.close()
        return web.json_response(result)
    accepted=False
    with tx(c):
        cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0",(r["code"],))
        if cur.rowcount==1:
            c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
            accepted=True
    if not accepted:
        c.close(); fail(404,"invitation not found")
    m=member_obj(c,w["id"],uid); c.close(); return web.json_response({"workspace":ws_obj(w),"member":m})


@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
    c=db(); w=get_ws(c,request.match_info["slug"]); uid=request["user"]["id"]
    role=role_of(c,w["id"],uid)
    if not role and w["join_mode"]=="invite_only":
        c.close(); fail(403,"forbidden")
    include_private=request.query.get("include_private","").lower() in ("1","true")
    include_archived=request.query.get("include_archived","").lower() in ("1","true")
    allow_private=role in ("owner","admin") and include_private
    rows=c.execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(w["id"],)).fetchall()
    channels=[]
    for ch in rows:
        if ch["is_archived"] and not include_archived: continue
        if ch["is_private"] and not allow_private and not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],uid)).fetchone(): continue
        channels.append(channel_obj(ch))
    states=[__import__("core").read_state(c,uid,ch["id"]) for ch in rows
            if (not ch["is_archived"] or include_archived) and
            (not ch["is_private"] or allow_private or c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],uid)).fetchone())]
    c.close()
    return web.json_response({"workspace":ws_obj(w),"channels":channels,"read_state":states})

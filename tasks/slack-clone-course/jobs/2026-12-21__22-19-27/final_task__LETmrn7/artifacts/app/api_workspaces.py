import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,ws_obj,channel_obj,get_ws,role_of,member_obj
routes=web.RouteTableDef()

def uid(request): return int(request["user"]["id"])
def admin(c,w,u): 
    if role_of(c,w,u) not in ("owner","admin"): fail(403,"forbidden")

@routes.post("/api/workspaces")
async def create_workspace(request):
    b=await parse_body(request); slug=b.get("slug"); name=b.get("name"); jm=b.get("join_mode","open")
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug) or not isinstance(name,str) or not name.strip() or (jm is not None and jm not in ("open","invite_only")): fail(400,"invalid workspace")
    jm=jm or "open"; u=uid(request)
    with tx() as c:
        if c.execute("SELECT 1 FROM workspaces WHERE slug=?",(slug,)).fetchone(): fail(409,"workspace exists")
        t=now(); x=c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,u,jm,t)); wid=x.lastrowid
        c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,u,"owner",t))
        x=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"general",0,0,"",0,u,t)); cid=x.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,u,t))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone(); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return web.json_response({"workspace":ws_obj(w),"general_channel":channel_obj(ch)},status=201)

@routes.get("/api/workspaces")
async def list_workspaces(request):
    c=db(); rows=c.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(uid(request),)).fetchall(); c.close()
    return web.json_response({"workspaces":[ws_obj(x) for x in rows]})

@routes.get("/api/workspaces/{slug}/members")
async def list_members(request):
    c=db(); w=get_ws(c,request.match_info["slug"])
    if not role_of(c,w["id"],uid(request)): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT user_id FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],)).fetchall()
    out=[member_obj(c,w["id"],x["user_id"]) for x in rows]; c.close()
    return web.json_response({"members":out})

@routes.patch("/api/workspaces/{slug}")
async def patch_workspace(request):
    b=await parse_body(request); c=db(); w=get_ws(c,request.match_info["slug"]); admin(c,w["id"],uid(request))
    name=b.get("name",w["name"]); jm=b.get("join_mode",w["join_mode"])
    if not isinstance(name,str) or not name.strip() or jm not in ("open","invite_only"): c.close(); fail(400,"invalid workspace")
    with tx(c): c.execute("UPDATE workspaces SET name=?,join_mode=? WHERE id=?",(name,jm,w["id"]))
    r=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone(); c.close()
    return web.json_response({"workspace":ws_obj(r)})

@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patch_member(request):
    b=await parse_body(request); role=b.get("role"); target=request.match_info["user_id"]
    if not target.isdigit(): fail(404,"user not found")
    c=db(); w=get_ws(c,request.match_info["slug"]); caller=role_of(c,w["id"],uid(request))
    if caller not in ("owner","admin"): c.close(); fail(403,"forbidden")
    if role not in ("admin","member","guest"): c.close(); fail(400,"invalid role")
    m=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],int(target))).fetchone()
    if not m: c.close(); fail(404,"member not found")
    if m["role"]=="owner": c.close(); fail(403,"owner protected")
    if caller=="admin" and m["role"]=="admin" and int(target)!=uid(request): c.close(); fail(403,"forbidden")
    with tx(c): c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],int(target)))
    out=member_obj(c,w["id"],int(target)); c.close()
    return web.json_response({"member":out})

import time, secrets
from datetime import datetime, timezone, timedelta
from core import as_id, is_int, invitation_obj, user_by_id

@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer_ownership(request):
    b=await parse_body(request); c=db(); w=get_ws(c,request.match_info["slug"]); u=uid(request)
    if role_of(c,w["id"],u)!="owner": c.close(); fail(403,"forbidden")
    target=as_id(b.get("new_owner_id"))
    if target is None: c.close(); fail(400,"invalid owner")
    m=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone()
    if not m or m["role"]!="admin": c.close(); fail(400,"target must be admin")
    with tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],u))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],target))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(target,w["id"]))
    w2=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone(); mo=member_obj(c,w["id"],target); c.close()
    return web.json_response({"workspace":ws_obj(w2),"member":mo})

@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    b=await parse_body(request); c=db(); w=get_ws(c,request.match_info["slug"]); u=uid(request)
    if role_of(c,w["id"],u) not in ("owner","admin"): c.close(); fail(403,"forbidden")
    for k in ("max_uses","expires_in_seconds"):
        if k in b and b[k] is not None:
            if k=="max_uses" and (not is_int(b[k]) or b[k]<1): c.close(); fail(400,"invalid invitation")
            if k=="expires_in_seconds" and not is_int(b[k]): c.close(); fail(400,"invalid invitation")
    iid=as_id(b.get("invited_user_id")) if b.get("invited_user_id") is not None else None
    if b.get("invited_user_id") is not None and iid is None: c.close(); fail(400,"invalid invited user")
    iu=user_by_id(c,iid) if iid is not None else None
    un=b.get("invited_username")
    if un is not None and not isinstance(un,str): c.close(); fail(400,"invalid username")
    uu=c.execute("SELECT * FROM users WHERE username=?",(un,)).fetchone() if un is not None else None
    if iid is not None and not iu or un is not None and not uu: c.close(); fail(404,"user not found")
    if iid is not None and un is not None and iid!=int(uu["id"]): c.close(); fail(400,"target mismatch")
    target=iid if iid is not None else (int(uu["id"]) if uu else None)
    mx=b.get("max_uses") if b.get("max_uses") is not None else 1
    if target is not None: mx=1
    created=now(); exp=None
    if b.get("expires_in_seconds") is not None:
        exp=(datetime.now(timezone.utc)+timedelta(seconds=b["expires_in_seconds"])).isoformat(timespec="milliseconds").replace("+00:00","Z")
    code=secrets.token_hex(8)
    with tx(c):
        c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,w["id"],u,target,mx,0,exp,created))
    r=c.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone(); c.close()
    return web.json_response({"invitation":invitation_obj(r)},status=201)

def active_inv(r):
    if r["revoked"] or int(r["uses"])>=int(r["max_uses"]): return False
    if r["expires_at"]:
        try:
            return datetime.fromisoformat(r["expires_at"].replace("Z","+00:00")).timestamp()>time.time()
        except: return False
    return True

@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    c=db(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],uid(request)) not in ("owner","admin"): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at",(w["id"],)).fetchall()
    out=[invitation_obj(r) for r in rows if active_inv(r)]; c.close()
    return web.json_response({"invitations":out})

@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_invitation(request):
    c=db(); w=get_ws(c,request.match_info["slug"])
    if role_of(c,w["id"],uid(request)) not in ("owner","admin"): c.close(); fail(403,"forbidden")
    r=c.execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(request.match_info["code"],w["id"])).fetchone()
    if not r: c.close(); fail(404,"invitation not found")
    with tx(c): c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(r["code"],))
    c.close(); return web.json_response({"deleted":True})

@routes.post("/api/invitations/{code}/accept")
async def accept_invitation(request):
    c=db(); r=c.execute("SELECT * FROM invitations WHERE code=?",(request.match_info["code"],)).fetchone()
    if not r or not active_inv(r): c.close(); fail(404,"invitation not found")
    u=uid(request)
    if r["invited_user_id"] is not None and int(r["invited_user_id"])!=u: c.close(); fail(403,"forbidden")
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
    existing=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],u)).fetchone()
    if existing:
        mo=member_obj(c,w["id"],u); c.close(); return web.json_response({"workspace":ws_obj(w),"member":mo})
    with tx(c):
        changed=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0",(r["code"],)).rowcount
        if not changed: fail(404,"invitation not found")
        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],u,"member",now()))
    w2=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone(); mo=member_obj(c,w["id"],u); c.close()
    return web.json_response({"workspace":ws_obj(w2),"member":mo})

@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
    c=db(); w=get_ws(c,request.match_info["slug"]); u=uid(request); role=role_of(c,w["id"],u)
    if not role and w["join_mode"]=="invite_only": c.close(); fail(403,"forbidden")
    incp=request.query.get("include_private","").lower() in ("1","true")
    inca=request.query.get("include_archived","").lower() in ("1","true")
    rows=c.execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(w["id"],)).fetchall()
    out=[]
    for ch in rows:
        if ch["is_archived"] and not inca: continue
        if ch["is_private"] and not (role and (int(ch["is_private"])==0 or __import__("core").is_ch_member(c,ch["id"],u) or (incp and role in ("owner","admin")))): continue
        if not ch["is_private"] or __import__("core").is_ch_member(c,ch["id"],u) or (incp and role in ("owner","admin")): out.append(__import__("core").channel_obj(ch))
    states=[__import__("core").read_state(c,u,x["id"]) for x in rows if (not x["is_archived"] or inca) and (not x["is_private"] or __import__("core").is_ch_member(c,x["id"],u) or (incp and role in ("owner","admin")))]
    c.close(); return web.json_response({"workspace":ws_obj(w),"channels":out,"read_state":states})

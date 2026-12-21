import re, secrets
from aiohttp import web
from core import _CONN,tx,now,parse_body,fail,as_id,ws_obj,channel_obj,user_obj,user_by_id,get_ws,role_of,member_obj
routes=web.RouteTableDef()
def admin(uid,wid): return role_of(uid,wid) in ("owner","admin")
@routes.post("/api/workspaces")
async def create(request):
    b=await parse_body(request); slug=b.get("slug"); name=b.get("name"); jm=b.get("join_mode") or "open"
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug): fail(400,"invalid slug")
    if not isinstance(name,str) or not name.strip(): fail(400,"invalid name")
    if jm not in ("open","invite_only"): fail(400,"invalid join mode")
    if _CONN.execute("SELECT 1 FROM workspaces WHERE slug=?",(slug,)).fetchone(): fail(409,"workspace exists")
    t=now(); uid=request["user"]["id"]
    with tx() as c:
        c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,jm,t))
        wid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,uid,"owner",t))
        c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"general",0,0,"",0,uid,t))
        cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
    return web.json_response({"workspace":ws_obj(_CONN.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()),"general_channel":channel_obj(_CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone())},status=201)
@routes.get("/api/workspaces")
async def listing(request):
    rows=_CONN.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(request["user"]["id"],)).fetchall()
    return web.json_response({"workspaces":[ws_obj(r) for r in rows]})
@routes.get("/api/workspaces/{slug}/members")
async def members(request):
    w=get_ws(request.match_info["slug"])
    if not role_of(request["user"]["id"],w["id"]): fail(403,"not a member")
    return web.json_response({"members":[member_obj(r) for r in _CONN.execute("SELECT * FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],)).fetchall()]})
@routes.patch("/api/workspaces/{slug}")
async def patch_ws(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if not admin(uid,w["id"]): fail(403,"forbidden")
    b=await parse_body(request)
    if "name" in b and (not isinstance(b["name"],str) or not b["name"].strip()): fail(400,"invalid name")
    if "join_mode" in b and b["join_mode"] not in ("open","invite_only"): fail(400,"invalid join mode")
    vals=[]; args=[]
    if "name" in b: vals.append("name=?"); args.append(b["name"])
    if "join_mode" in b: vals.append("join_mode=?"); args.append(b["join_mode"])
    if vals:
        args.append(w["id"])
        with tx() as c:c.execute("UPDATE workspaces SET "+",".join(vals)+" WHERE id=?",args)
    return web.json_response({"workspace":ws_obj(_CONN.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone())})
@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patch_member(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; target=as_id(request.match_info["user_id"])
    caller=role_of(uid,w["id"])
    if caller not in ("owner","admin"): fail(403,"forbidden")
    b=await parse_body(request); role=b.get("role")
    if role not in ("admin","member","guest"): fail(400,"invalid role")
    if not target or not _CONN.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone(): fail(404,"member not found")
    old=role_of(target,w["id"])
    if old=="owner": fail(403,"forbidden")
    if caller=="admin" and old=="admin" and target!=uid: fail(403,"forbidden")
    with tx() as c:c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],target))
    return web.json_response({"member":member_obj(_CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone())})

import time
from datetime import datetime, timezone, timedelta
from core import invitation_obj, is_int

@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer_ownership(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"])!="owner": fail(403,"forbidden")
    b=await parse_body(request); target=as_id(b.get("new_owner_id"))
    if target is None or role_of(target,w["id"])!="admin": fail(400,"invalid new owner")
    t=now()
    with tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],target))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(target,w["id"]))
    return web.json_response({"workspace":ws_obj(_CONN.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()),"member":member_obj(_CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone())})

def _expires_value(seconds, created):
    if seconds is None: return None
    base=datetime.fromisoformat(created.replace("Z","+00:00"))
    return (base+timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00","Z")
def _expired(value):
    if value is None: return False
    return datetime.fromisoformat(value.replace("Z","+00:00")) <= datetime.now(timezone.utc)

@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    b=await parse_body(request)
    mx=b.get("max_uses",None)
    if mx is not None and (not is_int(mx) or mx<1): fail(400,"invalid max_uses")
    ex=b.get("expires_in_seconds",None)
    if ex is not None and not is_int(ex): fail(400,"invalid expiry")
    iid=b.get("invited_user_id",None); username=b.get("invited_username",None)
    if iid is not None and as_id(iid) is None: fail(400,"invalid invited user")
    if username is not None and not isinstance(username,str): fail(400,"invalid invited username")
    iu=None
    if iid is not None:
        iu=user_by_id(as_id(iid))
        if not iu: fail(404,"user not found")
    if username is not None:
        uu=_CONN.execute("SELECT * FROM users WHERE username=?",(username,)).fetchone()
        if not uu: fail(404,"user not found")
        if iu and iu["id"]!=uu["id"]: fail(400,"target mismatch")
        iu=uu
    if iu: mx=1
    if mx is None: mx=1
    created=now(); expires=_expires_value(ex,created); code=secrets.token_hex(8)
    with tx() as c:
        c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,w["id"],uid,iu["id"] if iu else None,mx,0,expires,created))
    return web.json_response({"invitation":invitation_obj(_CONN.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone())},status=201)

@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    rows=_CONN.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR expires_at>?) ORDER BY created_at",(w["id"],now())).fetchall()
    return web.json_response({"invitations":[invitation_obj(r) for r in rows]})

@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_invitation(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    code=request.match_info["code"]
    r=_CONN.execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(code,w["id"])).fetchone()
    if not r: fail(404,"invitation not found")
    with tx() as c:c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(code,))
    return web.json_response({"deleted":True})

@routes.post("/api/invitations/{code}/accept")
async def accept_invitation(request):
    code=request.match_info["code"]; uid=request["user"]["id"]; t=time.time()
    r=_CONN.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone()
    if not r or r["revoked"] or r["uses"]>=r["max_uses"] or _expired(r["expires_at"]): fail(404,"invitation not found")
    if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: fail(403,"invitation targeted")
    existing=_CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(r["workspace_id"],uid)).fetchone()
    if existing:
        return web.json_response({"workspace":ws_obj(_CONN.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()),"member":member_obj(existing)})
    with tx() as c:
        changed=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)",(code,now())).rowcount
        if not changed: fail(404,"invitation not found")
        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(r["workspace_id"],uid,"member",now()))
    m=_CONN.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(r["workspace_id"],uid)).fetchone()
    return web.json_response({"workspace":ws_obj(_CONN.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()),"member":member_obj(m)})

@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=role_of(uid,w["id"])
    if not role and w["join_mode"]=="invite_only": fail(403,"not a member")
    inc_arch=str(request.query.get("include_archived","")).lower() in ("1","true")
    inc_priv=str(request.query.get("include_private","")).lower() in ("1","true") and role in ("owner","admin")
    rows=_CONN.execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(w["id"],)).fetchall()
    out=[]
    for c in rows:
        if c["is_archived"] and not inc_arch: continue
        if c["is_private"] and not (inc_priv or _CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(c["id"],uid)).fetchone()): continue
        out.append(channel_obj(c))
    return web.json_response({"workspace":ws_obj(w),"channels":out,"read_state":[__import__("core").read_state(uid,c["id"]) for c in [_CONN.execute("SELECT * FROM channels WHERE id=?",(x["id"],)).fetchone() for x in out]]})

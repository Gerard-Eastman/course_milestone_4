import re
from aiohttp import web
from core import *
from server import routes, json_response
def admin(uid,wid):
    if role_of(uid,wid) not in ("owner","admin"): fail(403,"forbidden")
@routes.post("/api/workspaces")
async def create_workspace(request):
    b=parse_body(request); slug=b.get("slug"); name=b.get("name"); jm=b.get("join_mode") or "open"
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug) or not isinstance(name,str) or not name.strip() or jm not in ("open","invite_only"): fail(400,"invalid workspace")
    uid=request["user"]["id"]
    with tx() as c:
        try:
            c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,jm,now()))
            wid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,uid,"owner",now()))
            c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"general",0,0,"",0,uid,now()))
            cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,now()))
        except Exception as e:
            if "UNIQUE" in str(e): fail(409,"workspace already exists")
            raise
    return json_response({"workspace":ws_obj(get_ws(slug)),"general_channel":channel_obj(get_channel(cid))},201)
@routes.get("/api/workspaces")
async def list_workspaces(request):
    rows=db().execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(request["user"]["id"],)).fetchall()
    return json_response({"workspaces":[ws_obj(x) for x in rows]})
@routes.get("/api/workspaces/{slug}/members")
async def list_members(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if not role_of(uid,w["id"]): fail(403,"forbidden")
    rows=db().execute("SELECT * FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],))
    return json_response({"members":[member_obj(x) for x in rows]})
@routes.patch("/api/workspaces/{slug}")
async def patch_workspace(request):
    w=get_ws(request.match_info["slug"]); admin(request["user"]["id"],w["id"]); b=parse_body(request)
    name=b.get("name",w["name"]); jm=b.get("join_mode",w["join_mode"])
    if not isinstance(name,str) or not name.strip() or jm not in ("open","invite_only"): fail(400,"invalid workspace")
    with tx() as c: c.execute("UPDATE workspaces SET name=?,join_mode=? WHERE id=?",(name,jm,w["id"]))
    return json_response({"workspace":ws_obj(get_ws(w["slug"]))})
@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patch_member(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; caller=role_of(uid,w["id"]); target=as_id(request.match_info["user_id"])
    if caller not in ("owner","admin"): fail(403,"forbidden")
    b=parse_body(request); role=b.get("role")
    if role not in ("admin","member","guest"): fail(400,"invalid role")
    if not target or not db().execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone(): fail(404,"member not found")
    old=role_of(target,w["id"])
    if old=="owner" or (caller=="admin" and old=="admin" and target!=uid): fail(403,"forbidden")
    with tx() as c: c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],target))
    return json_response({"member":member_obj(db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone())})
import time
@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer_ownership(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"])!="owner": fail(403,"forbidden")
    b=parse_body(request); target=as_id(b.get("new_owner_id"))
    if target is None: fail(400,"invalid owner")
    r=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone()
    if not r or r["role"]!="admin": fail(400,"target must be admin")
    with tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],target))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(target,w["id"]))
    return json_response({"workspace":ws_obj(get_ws(w["slug"])),"member":member_obj(db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone())})
@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; admin(uid,w["id"]); b=parse_body(request)
    mv=b.get("max_uses"); ev=b.get("expires_in_seconds"); iid=b.get("invited_user_id"); un=b.get("invited_username")
    if mv is not None and (not is_int(mv) or mv<1): fail(400,"invalid max_uses")
    if ev is not None and not is_int(ev): fail(400,"invalid expiry")
    if iid is not None and as_id(iid) is None: fail(400,"invalid user id")
    if un is not None and not isinstance(un,str): fail(400,"invalid username")
    byid=user_by_id(as_id(iid)) if iid is not None else None
    byname=db().execute("SELECT * FROM users WHERE username=?",(un,)).fetchone() if un is not None else None
    if iid is not None and not byid: fail(404,"user not found")
    if un is not None and not byname: fail(404,"user not found")
    if byid and byname and byid["id"]!=byname["id"]: fail(400,"users differ")
    target=(byid or byname); target_id=target["id"] if target else None
    if target_id: mv=1
    created=now(); exp=str(time.time()+ev) if ev is not None else None; code=secrets.token_hex(8)
    with tx() as c: c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,w["id"],uid,target_id,mv or 1,0,exp,created))
    return json_response({"invitation":invitation_obj(db().execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone())},201)
@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    w=get_ws(request.match_info["slug"]); admin(request["user"]["id"],w["id"]); t=time.time()
    rows=db().execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses ORDER BY created_at",(w["id"],))
    return json_response({"invitations":[invitation_obj(x) for x in rows if x["expires_at"] is None or float(x["expires_at"])>t]})
@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_invitation(request):
    w=get_ws(request.match_info["slug"]); admin(request["user"]["id"],w["id"])
    with tx() as c: c.execute("UPDATE invitations SET revoked=1 WHERE workspace_id=? AND code=?",(w["id"],request.match_info["code"]))
    if not db().execute("SELECT 1 FROM invitations WHERE workspace_id=? AND code=?",(w["id"],request.match_info["code"])).fetchone(): fail(404,"invitation not found")
    return json_response({"deleted":True})
@routes.post("/api/invitations/{code}/accept")
async def accept_invitation(request):
    code=request.match_info["code"]; uid=request["user"]["id"]; t=time.time()
    r=db().execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone()
    if not r or r["revoked"] or r["uses"]>=r["max_uses"] or (r["expires_at"] is not None and float(r["expires_at"])<=t): fail(404,"invitation not found")
    if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: fail(403,"forbidden")
    w=get_ws(db().execute("SELECT slug FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()["slug"])
    existing=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone()
    if existing: return json_response({"workspace":ws_obj(w),"member":member_obj(existing)})
    with tx() as c:
        cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0",(code,))
        if cur.rowcount!=1: fail(404,"invitation not found")
        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
    m=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone()
    return json_response({"workspace":ws_obj(get_ws(w["slug"])),"member":member_obj(m)})
@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=role_of(uid,w["id"])
    if not role and w["join_mode"]=="invite_only": fail(403,"forbidden")
    incp=request.query.get("include_private","").lower() in ("1","true")
    inca=request.query.get("include_archived","").lower() in ("1","true")
    allow_private=incp and role in ("owner","admin")
    rows=db().execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(w["id"],)).fetchall()
    out=[]
    for c in rows:
        if c["is_archived"] and not inca: continue
        if c["is_private"] and not (allow_private or is_ch_member(uid,c["id"])): continue
        out.append(channel_obj(c))
    return json_response({"workspace":ws_obj(w),"channels":out,"read_state":[read_state(uid,c["id"]) for c in rows if (not c["is_archived"] or inca) and (not c["is_private"] or allow_private or is_ch_member(uid,c["id"]))]})

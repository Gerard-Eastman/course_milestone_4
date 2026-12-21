import re
from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,user_obj,user_by_id,ws_obj,channel_obj,get_ws,role_of,member_obj
routes=web.RouteTableDef()
@routes.post("/api/workspaces")
async def create_workspace(request):
    b=await parse_body(request); slug=b.get("slug"); name=b.get("name"); jm=b.get("join_mode") or "open"
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug): fail(400,"invalid slug")
    if not isinstance(name,str) or not name.strip(): fail(400,"invalid name")
    if jm not in ("open","invite_only"): fail(400,"invalid join_mode")
    uid=request["user"]["id"]; t=now()
    with tx() as c:
        w=c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,jm,t)); wid=w.lastrowid
        c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,uid,"owner",t))
        q=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"general",0,0,"",0,uid,t)); cid=q.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
    return web.json_response({"workspace":ws_obj(db().execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()),"general_channel":channel_obj(db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone())},status=201)
@routes.get("/api/workspaces")
async def list_workspaces(request):
    rows=db().execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(request["user"]["id"],)).fetchall()
    return web.json_response({"workspaces":[ws_obj(x) for x in rows]})
@routes.get("/api/workspaces/{slug}/members")
async def list_members(request):
    w=get_ws(request.match_info["slug"])
    if not role_of(request["user"]["id"],w["id"]): fail(403,"not a member")
    rows=db().execute("SELECT * FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],)).fetchall()
    return web.json_response({"members":[member_obj(x) for x in rows]})
@routes.patch("/api/workspaces/{slug}")
async def patch_workspace(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    b=await parse_body(request); vals=[]; args=[]
    if "name" in b:
        if not isinstance(b["name"],str) or not b["name"].strip(): fail(400,"invalid name")
        vals.append("name=?"); args.append(b["name"])
    if "join_mode" in b:
        if b["join_mode"] not in ("open","invite_only"): fail(400,"invalid join_mode")
        vals.append("join_mode=?"); args.append(b["join_mode"])
    if vals:
        args.append(w["id"])
        with tx() as c:c.execute("UPDATE workspaces SET "+",".join(vals)+" WHERE id=?",args)
    return web.json_response({"workspace":ws_obj(db().execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone())})
@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patch_member(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; actor=role_of(uid,w["id"]); target=as_id(request.match_info["user_id"])
    if actor not in ("owner","admin"): fail(403,"forbidden")
    b=await parse_body(request); role=b.get("role")
    if role not in ("admin","member","guest"): fail(400,"invalid role")
    row=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone()
    if not row: fail(404,"member not found")
    if row["role"]=="owner": fail(403,"cannot modify owner")
    if actor=="admin" and row["role"]=="admin" and target!=uid: fail(403,"forbidden")
    with tx() as c:c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],target))
    return web.json_response({"member":member_obj(db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone())})
import secrets, time
from core import invitation_obj,is_ch_member,read_state
@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer_ownership(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if uid!=w["owner_id"]: fail(403,"forbidden")
    b=await parse_body(request); target=as_id(b.get("new_owner_id"))
    if target is None: fail(400,"invalid new owner")
    r=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone()
    if not r or r["role"]!="admin": fail(400,"target must be admin")
    with tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],target))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(target,w["id"]))
    nw=db().execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()
    nm=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target)).fetchone()
    return web.json_response({"workspace":ws_obj(nw),"member":member_obj(nm)})
@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    b=await parse_body(request)
    mi=b.get("max_uses"); ei=b.get("expires_in_seconds")
    if mi is not None and (not isinstance(mi,int) or isinstance(mi,bool) or mi<1): fail(400,"invalid max_uses")
    if ei is not None and (not isinstance(ei,int) or isinstance(ei,bool)): fail(400,"invalid expiry")
    iid=b.get("invited_user_id"); iun=b.get("invited_username")
    if iid is not None and as_id(iid) is None: fail(400,"invalid invited_user_id")
    if iun is not None and not isinstance(iun,str): fail(400,"invalid invited_username")
    byid=user_by_id(as_id(iid)) if iid is not None else None
    byname=db().execute("SELECT * FROM users WHERE username=?",(iun,)).fetchone() if iun is not None else None
    if iid is not None and not byid: fail(404,"user not found")
    if iun is not None and not byname: fail(404,"user not found")
    if byid and byname and byid["id"]!=byname["id"]: fail(400,"different users")
    target=(byid or byname)
    maxuses=1 if target else (mi if mi is not None else 1)
    created=now(); expiry=None if ei is None else str(time.time()+ei)
    code=secrets.token_hex(8)
    with tx() as c:
        c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,revoked,created_at) VALUES(?,?,?,?,?,?,?,?,?)",(code,w["id"],uid,target["id"] if target else None,maxuses,0,expiry,0,created))
    return web.json_response({"invitation":invitation_obj(db().execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone())},status=201)
@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    nowv=time.time()
    rows=db().execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses ORDER BY created_at",(w["id"],)).fetchall()
    return web.json_response({"invitations":[invitation_obj(r) for r in rows if r["expires_at"] is None or float(r["expires_at"])>nowv]})
@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_invitation(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if role_of(uid,w["id"]) not in ("owner","admin"): fail(403,"forbidden")
    r=db().execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(request.match_info["code"],w["id"])).fetchone()
    if not r: fail(404,"invitation not found")
    with tx() as c:c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(r["code"],))
    return web.json_response({"deleted":True})
@routes.post("/api/invitations/{code}/accept")
async def accept_invitation(request):
    code=request.match_info["code"]; r=db().execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone()
    if not r: fail(404,"invitation not found")
    if r["revoked"] or r["uses"]>=r["max_uses"] or (r["expires_at"] is not None and time.time()>=float(r["expires_at"])): fail(404,"invitation unavailable")
    uid=request["user"]["id"]
    if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: fail(403,"invitation targeted")
    w=get_ws(str(r["workspace_id"])) if False else db().execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
    existing=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone()
    if existing:
        return web.json_response({"workspace":ws_obj(w),"member":member_obj(existing)})
    with tx() as c:
        cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0",(code,))
        if cur.rowcount!=1: fail(404,"invitation unavailable")
        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",now()))
    m=db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone()
    return web.json_response({"workspace":ws_obj(w),"member":member_obj(m)})
@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=role_of(uid,w["id"])
    if not role and w["join_mode"]=="invite_only": fail(403,"not a member")
    incpriv=request.query.get("include_private","").lower() in ("1","true")
    incarch=request.query.get("include_archived","").lower() in ("1","true")
    rows=db().execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(w["id"],)).fetchall()
    out=[]
    for ch in rows:
        if ch["is_archived"] and not incarch: continue
        if ch["is_private"] and not is_ch_member(uid,ch["id"]) and not (incpriv and role in ("owner","admin")): continue
        if not ch["is_private"] or is_ch_member(uid,ch["id"]) or (incpriv and role in ("owner","admin")): out.append(channel_obj(ch))
    return web.json_response({"workspace":ws_obj(w),"channels":out,"read_state":[read_state(uid,x["id"]) for x in out]})

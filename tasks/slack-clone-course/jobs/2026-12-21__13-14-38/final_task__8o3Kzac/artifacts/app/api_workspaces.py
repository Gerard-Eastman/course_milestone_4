import re
from aiohttp import web
import core

routes = web.RouteTableDef()

def owner_admin(uid, ws):
    role = core.role_of(uid, ws["id"])
    if role not in ("owner","admin"):
        core.fail(403, "forbidden")
    return role

@routes.post("/api/workspaces")
async def create_workspace(request):
    b = await core.parse_body(request); uid=request["user"]["id"]
    slug,name=b.get("slug"),b.get("name")
    mode=b.get("join_mode") or "open"
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug): core.fail(400,"invalid slug")
    if not isinstance(name,str) or not name.strip(): core.fail(400,"invalid name")
    if mode not in ("open","invite_only"): core.fail(400,"invalid join_mode")
    with core.tx() as c:
        if c.execute("SELECT 1 FROM workspaces WHERE slug=?",(slug,)).fetchone(): core.fail(409,"workspace exists")
        t=core.now()
        cur=c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,mode,t))
        wid=cur.lastrowid
        c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,uid,"owner",t))
        cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?)",(wid,"general",0,"",0,uid,t))
        cid=cur.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
        ws=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone(); ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return web.json_response({"workspace":core.ws_obj(ws),"general_channel":core.channel_obj(ch)},status=201)

@routes.get("/api/workspaces")
async def list_workspaces(request):
    rows=core.db().execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(request["user"]["id"],)).fetchall()
    return web.json_response({"workspaces":[core.ws_obj(x) for x in rows]})

@routes.get("/api/workspaces/{slug}/members")
async def list_members(request):
    ws=core.get_ws(request.match_info["slug"])
    if core.role_of(request["user"]["id"],ws["id"]) is None: core.fail(403,"forbidden")
    rows=core.db().execute("SELECT * FROM members WHERE workspace_id=? ORDER BY user_id",(ws["id"],)).fetchall()
    return web.json_response({"members":[core.member_obj(x) for x in rows]})

@routes.patch("/api/workspaces/{slug}")
async def patch_workspace(request):
    ws=core.get_ws(request.match_info["slug"]); owner_admin(request["user"]["id"],ws); b=await core.parse_body(request)
    if "name" in b and (not isinstance(b["name"],str) or not b["name"].strip()): core.fail(400,"invalid name")
    if "join_mode" in b and b["join_mode"] not in ("open","invite_only"): core.fail(400,"invalid join_mode")
    vals=[]; args=[]
    for k in ("name","join_mode"):
        if k in b: vals.append(k+"=?"); args.append(b[k])
    if vals:
        args.append(ws["id"])
        with core.tx() as c: c.execute("UPDATE workspaces SET "+",".join(vals)+" WHERE id=?",args)
    return web.json_response({"workspace":core.ws_obj(core.get_ws(ws["slug"]))})

@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patch_member(request):
    ws=core.get_ws(request.match_info["slug"]); uid=request["user"]["id"]; caller=core.role_of(uid,ws["id"])
    if caller not in ("owner","admin"): core.fail(403,"forbidden")
    target=core.as_id(request.match_info["user_id"])
    if target is None or not core.user_by_id(target): core.fail(404,"user not found")
    b=await core.parse_body(request); role=b.get("role")
    if role not in ("admin","member","guest"): core.fail(400,"invalid role")
    old=core.db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(ws["id"],target)).fetchone()
    if not old: core.fail(404,"member not found")
    if target==ws["owner_id"]: core.fail(403,"cannot modify owner")
    if caller=="admin" and old["role"]=="admin" and target!=uid: core.fail(403,"forbidden")
    with core.tx() as c: c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,ws["id"],target))
    return web.json_response({"member":core.member_obj(core.db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(ws["id"],target)).fetchone())})

@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer_ownership(request):
    ws=core.get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if uid != ws["owner_id"]: core.fail(403,"forbidden")
    b=await core.parse_body(request); target=core.as_id(b.get("new_owner_id"))
    if target is None: core.fail(400,"invalid new owner")
    m=core.db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(ws["id"],target)).fetchone()
    if not m or m["role"]!="admin": core.fail(400,"target must be admin")
    with core.tx() as c:
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(ws["id"],uid))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(ws["id"],target))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(target,ws["id"]))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(ws["id"],)).fetchone()
        mm=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(ws["id"],target)).fetchone()
    return web.json_response({"workspace":core.ws_obj(w),"member":core.member_obj(mm)})

def _invite_active(row):
    import time
    return row and not row["revoked"] and int(row["uses"]) < int(row["max_uses"]) and (row["expires_at"] is None or float(row["expires_at"]) > time.time())

@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    ws=core.get_ws(request.match_info["slug"])
    if core.role_of(request["user"]["id"],ws["id"]) not in ("owner","admin"): core.fail(403,"forbidden")
    b=await core.parse_body(request)
    import time,secrets
    mi=b.get("max_uses"); ei=b.get("expires_in_seconds")
    if mi is not None and (not core.is_int(mi) or mi<1): core.fail(400,"invalid max_uses")
    if ei is not None and not core.is_int(ei): core.fail(400,"invalid expiry")
    iid=b.get("invited_user_id"); iun=b.get("invited_username")
    if iid is not None and core.as_id(iid) is None: core.fail(400,"invalid invited user")
    if iun is not None and not isinstance(iun,str): core.fail(400,"invalid invited username")
    byid=core.user_by_id(core.as_id(iid)) if iid is not None else None
    byname=core.db().execute("SELECT * FROM users WHERE username=?",(iun,)).fetchone() if iun is not None else None
    if iid is not None and not byid: core.fail(404,"user not found")
    if iun is not None and not byname: core.fail(404,"user not found")
    if byid and byname and byid["id"] != byname["id"]: core.fail(400,"target mismatch")
    target=(byid or byname)
    created=core.now(); exp=None
    if ei is not None: exp=str(time.time()+ei)
    code=secrets.token_hex(8); maxuses=1 if target else (mi if mi is not None else 1)
    with core.tx() as c:
        c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",
                  (code,ws["id"],request["user"]["id"],target["id"] if target else None,maxuses,0,exp,created))
        row=c.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone()
    return web.json_response({"invitation":core.invitation_obj(row)},status=201)

@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    ws=core.get_ws(request.match_info["slug"])
    if core.role_of(request["user"]["id"],ws["id"]) not in ("owner","admin"): core.fail(403,"forbidden")
    rows=core.db().execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses",(ws["id"],)).fetchall()
    rows=[r for r in rows if _invite_active(r)]
    return web.json_response({"invitations":[core.invitation_obj(r) for r in rows]})

@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_invitation(request):
    ws=core.get_ws(request.match_info["slug"])
    if core.role_of(request["user"]["id"],ws["id"]) not in ("owner","admin"): core.fail(403,"forbidden")
    row=core.db().execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(request.match_info["code"],ws["id"])).fetchone()
    if not row: core.fail(404,"invitation not found")
    with core.tx() as c: c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(row["code"],))
    return web.json_response({"deleted":True})

@routes.post("/api/invitations/{code}/accept")
async def accept_invitation(request):
    row=core.db().execute("SELECT * FROM invitations WHERE code=?",(request.match_info["code"],)).fetchone()
    if not _invite_active(row): core.fail(404,"invitation not found")
    uid=request["user"]["id"]
    if row["invited_user_id"] is not None and row["invited_user_id"] != uid: core.fail(403,"forbidden")
    existing=core.db().execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(row["workspace_id"],uid)).fetchone()
    ws=core.db().execute("SELECT * FROM workspaces WHERE id=?",(row["workspace_id"],)).fetchone()
    if existing:
        return web.json_response({"workspace":core.ws_obj(ws),"member":core.member_obj(existing)})
    with core.tx() as c:
        changed=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND revoked=0 AND uses<max_uses",(row["code"],)).rowcount
        if not changed: core.fail(404,"invitation not found")
        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(row["workspace_id"],uid,"member",core.now()))
        m=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(row["workspace_id"],uid)).fetchone()
    return web.json_response({"workspace":core.ws_obj(ws),"member":core.member_obj(m)})

@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
    ws=core.get_ws(request.match_info["slug"]); uid=request["user"]["id"]; role=core.role_of(uid,ws["id"])
    if role is None and ws["join_mode"]=="invite_only": core.fail(403,"forbidden")
    q=request.query; incp=str(q.get("include_private","")).lower() in ("1","true")
    inca=str(q.get("include_archived","")).lower() in ("1","true")
    rows=core.db().execute("SELECT * FROM channels WHERE workspace_id=? ORDER BY id",(ws["id"],)).fetchall()
    chans=[]
    for rr in rows:
        c=rr
        if c["is_dm"]: continue
        if c["is_archived"] and not inca: continue
        if c["is_private"] and not core.is_ch_member(uid,c["id"]) and not (incp and role in ("owner","admin")): continue
        chans.append(core.channel_obj(c))
    states=[core.read_state(uid,c["id"]) for c in chans]
    return web.json_response({"workspace":core.ws_obj(ws),"channels":chans,"read_state":states})

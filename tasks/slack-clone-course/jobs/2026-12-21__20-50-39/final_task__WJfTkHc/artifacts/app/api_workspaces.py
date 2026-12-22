import re
from aiohttp import web
from core import *
from core import routes, response

def actor(request): return request["user"]["id"]

def require_role(c, wsid, uid, allowed=("owner","admin")):
    role=role_of(c,wsid,uid)
    if role not in allowed: fail(403,"forbidden")
    return role

@routes.post("/api/workspaces")
async def create_workspace(request):
    b=await parse_body(request); slug=b.get("slug"); name=b.get("name")
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug): fail(400,"invalid slug")
    if not isinstance(name,str) or not name.strip(): fail(400,"invalid name")
    mode=b.get("join_mode") or "open"
    if mode not in ("open","invite_only"): fail(400,"invalid join_mode")
    t=now()
    with tx() as c:
        cur=c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,actor(request),mode,t))
        wid=cur.lastrowid
        c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,actor(request),"owner",t))
        cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,"general",0,0,"",0,actor(request),t))
        cid=cur.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,actor(request),t))
        ws=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()
        ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return response({"workspace":ws_obj(ws),"general_channel":channel_obj(ch)},201)

@routes.get("/api/workspaces")
async def list_workspaces(request):
    c=db(); rows=c.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(actor(request),)).fetchall(); c.close()
    return response({"workspaces":[ws_obj(r) for r in rows]})

@routes.get("/api/workspaces/{slug}/members")
async def list_members(request):
    c=db(); ws=get_ws(c,request.match_info["slug"])
    if not role_of(c,ws["id"],actor(request)): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT user_id FROM members WHERE workspace_id=? ORDER BY user_id",(ws["id"],)).fetchall()
    out=[member_obj(c,ws["id"],r["user_id"]) for r in rows]; c.close()
    return response({"members":out})

@routes.patch("/api/workspaces/{slug}")
async def patch_workspace(request):
    b=await parse_body(request); c=db(); ws=get_ws(c,request.match_info["slug"]); require_role(c,ws["id"],actor(request)); c.close()
    if "name" in b and (not isinstance(b["name"],str) or not b["name"].strip()): fail(400,"invalid name")
    if "join_mode" in b and b["join_mode"] not in ("open","invite_only"): fail(400,"invalid join_mode")
    vals=[]; args=[]
    if "name" in b: vals.append("name=?"); args.append(b["name"])
    if "join_mode" in b: vals.append("join_mode=?"); args.append(b["join_mode"])
    if vals:
        with tx() as c:
            c.execute("UPDATE workspaces SET "+",".join(vals)+" WHERE id=? ",args+[ws["id"]])
            ws=c.execute("SELECT * FROM workspaces WHERE id=?",(ws["id"],)).fetchone()
    else:
        c=db(); ws=c.execute("SELECT * FROM workspaces WHERE id=?",(ws["id"],)).fetchone(); c.close()
    return response({"workspace":ws_obj(ws)})

@routes.patch("/api/workspaces/{slug}/members/{user_id}")
async def patch_member(request):
    uid=as_id(request.match_info["user_id"]); c=db(); ws=get_ws(c,request.match_info["slug"])
    caller=role_of(c,ws["id"],actor(request))
    if caller not in ("owner","admin"): c.close(); fail(403,"forbidden")
    b=await parse_body(request); role=b.get("role")
    if role not in ("admin","member","guest"): c.close(); fail(400,"invalid role")
    targetrow=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(ws["id"],uid)).fetchone()
    if uid is None or not targetrow: c.close(); fail(404,"member not found")
    target=targetrow["role"]
    if target=="owner" or (caller=="admin" and uid!=actor(request) and target=="admin"): c.close(); fail(403,"forbidden")
    c.close()
    with tx() as c:
        c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,ws["id"],uid))
        out=member_obj(c,ws["id"],uid)
    return response({"member":out})

@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(request):
    c=db(); ws=get_ws(c,request.match_info["slug"]); role=role_of(c,ws["id"],actor(request))
    if role not in ("owner","admin","member"): c.close(); fail(403,"forbidden")
    c.close()
    b=await parse_body(request); name=b.get("name"); private=b.get("is_private",False); topic=b.get("topic","")
    if private is None: private=False
    if topic is None: topic=""
    if role=="member" and private is True: fail(403,"forbidden")
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name): fail(400,"invalid name")
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250: fail(400,"invalid channel")
    if role=="member" and private: fail(403,"forbidden")
    with tx() as c:
        cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(ws["id"],name,int(private),0,topic,0,actor(request),now()))
        cid=cur.lastrowid; c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,actor(request),now()))
        ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    return response({"channel":channel_obj(ch)},201)

import secrets
from datetime import datetime, timezone, timedelta

def active_invite(r):
    if r["revoked"] or r["uses"] >= r["max_uses"]: return False
    if r["expires_at"] is not None and datetime.fromisoformat(r["expires_at"].replace("Z","+00:00")) <= datetime.now(timezone.utc): return False
    return True

@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer_ownership(request):
    b=await parse_body(request); uid=as_id(b.get("new_owner_id"))
    with tx() as c:
        ws=get_ws(c,request.match_info["slug"])
        if role_of(c,ws["id"],actor(request))!="owner": fail(403,"forbidden")
        if uid is None or role_of(c,ws["id"],uid)!="admin": fail(400,"target must be admin")
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(ws["id"],actor(request)))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(ws["id"],uid))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(uid,ws["id"]))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(ws["id"],)).fetchone()
        m=member_obj(c,ws["id"],uid)
    return response({"workspace":ws_obj(w),"member":m})

@routes.post("/api/workspaces/{slug}/invitations")
async def create_invitation(request):
    b=await parse_body(request)
    with tx() as c:
        ws=get_ws(c,request.match_info["slug"])
        if role_of(c,ws["id"],actor(request)) not in ("owner","admin"): fail(403,"forbidden")
        mi=b.get("max_uses"); ei=b.get("expires_in_seconds")
        if mi is not None and (not is_int(mi) or mi<1): fail(400,"invalid max_uses")
        if ei is not None and not is_int(ei): fail(400,"invalid expires_in_seconds")
        iid=as_id(b.get("invited_user_id")) if b.get("invited_user_id") is not None else None
        if b.get("invited_user_id") is not None and iid is None: fail(400,"invalid invited_user_id")
        if "invited_username" in b and b["invited_username"] is not None and not isinstance(b["invited_username"],str): fail(400,"invalid invited_username")
        byid=c.execute("SELECT * FROM users WHERE id=?",(iid,)).fetchone() if iid is not None else None
        byname=c.execute("SELECT * FROM users WHERE username=?",(b.get("invited_username"),)).fetchone() if b.get("invited_username") is not None else None
        if (iid is not None and not byid) or (b.get("invited_username") is not None and not byname): fail(404,"user not found")
        if byid and byname and byid["id"]!=byname["id"]: fail(400,"different users")
        target=byid["id"] if byid else (byname["id"] if byname else None)
        created=now(); exp=None
        if ei is not None:
            exp=(datetime.now(timezone.utc)+timedelta(seconds=ei)).isoformat(timespec="milliseconds").replace("+00:00","Z")
        code=secrets.token_hex(8)
        uses_limit=1 if target is not None else (mi or 1)
        c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,ws["id"],actor(request),target,uses_limit,0,exp,created))
        r=c.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone()
    return response({"invitation":invitation_obj(r)},201)

@routes.get("/api/workspaces/{slug}/invitations")
async def list_invitations(request):
    c=db(); ws=get_ws(c,request.match_info["slug"])
    if role_of(c,ws["id"],actor(request)) not in ("owner","admin"): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT * FROM invitations WHERE workspace_id=? ORDER BY created_at",(ws["id"],)).fetchall()
    out=[invitation_obj(r) for r in rows if active_invite(r)]; c.close()
    return response({"invitations":out})

@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke_invitation(request):
    with tx() as c:
        ws=get_ws(c,request.match_info["slug"])
        if role_of(c,ws["id"],actor(request)) not in ("owner","admin"): fail(403,"forbidden")
        r=c.execute("SELECT code FROM invitations WHERE code=? AND workspace_id=?",(request.match_info["code"],ws["id"])).fetchone()
        if not r: fail(404,"invitation not found")
        c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(r["code"],))
    return response({"deleted":True})

@routes.post("/api/invitations/{code}/accept")
async def accept_invitation(request):
    with tx() as c:
        r=c.execute("SELECT * FROM invitations WHERE code=?",(request.match_info["code"],)).fetchone()
        if not r or not active_invite(r): fail(404,"invitation not found")
        uid=actor(request)
        existing=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(r["workspace_id"],uid)).fetchone()
        if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: fail(403,"forbidden")
        if existing:
            m=member_obj(c,r["workspace_id"],uid); w=c.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
            return response({"workspace":ws_obj(w),"member":m})
        cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses AND revoked=0",(r["code"],))
        if cur.rowcount!=1: fail(404,"invitation not found")
        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(r["workspace_id"],uid,"member",now()))
        m=member_obj(c,r["workspace_id"],uid); w=c.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
    return response({"workspace":ws_obj(w),"member":m})

@routes.get("/api/workspaces/{slug}")
async def workspace_detail(request):
    c=db(); ws=get_ws(c,request.match_info["slug"]); uid=actor(request); role=role_of(c,ws["id"],uid)
    if not role and ws["join_mode"]=="invite_only": c.close(); fail(403,"forbidden")
    incp=request.query.get("include_private","").lower() in ("1","true")
    inca=request.query.get("include_archived","").lower() in ("1","true")
    rows=c.execute("SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id",(ws["id"],)).fetchall()
    out=[]
    for r in rows:
        if r["is_archived"] and not inca: continue
        if r["is_private"] and not is_ch_member(c,r["id"],uid) and not (incp and role in ("owner","admin")): continue
        out.append(channel_obj(r))
    states=[read_state(c,uid,r["id"]) for r in rows if (not r["is_archived"] or inca) and (not r["is_private"] or is_ch_member(c,r["id"],uid) or (incp and role in ("owner","admin")))]
    c.close()
    return response({"workspace":ws_obj(ws),"channels":out,"read_state":states})

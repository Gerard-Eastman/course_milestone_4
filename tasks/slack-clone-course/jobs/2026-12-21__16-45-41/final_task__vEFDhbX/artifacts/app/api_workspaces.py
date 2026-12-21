import re, secrets
from aiohttp import web
import core
routes=web.RouteTableDef()
def ws(c,slug):
    r=c.execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not r: core.fail(404,"workspace not found")
    return r
def ch(c,cid):
    r=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: core.fail(404,"channel not found")
    return r
def member(c,wid,uid):
    r=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone()
    return r
def member_obj(c,wid,r):
    u=c.execute("SELECT * FROM users WHERE id=?",(r["user_id"],)).fetchone()
    return {"user_id":int(r["user_id"]),"role":r["role"],"username":u["username"],"display_name":u["display_name"],"user":core.user_obj(u)}
@routes.post("/api/workspaces")
async def create(req):
    b=await core.parse_body(req); slug=b.get("slug"); name=b.get("name"); mode=b.get("join_mode") or "open"
    if not isinstance(slug,str) or not re.fullmatch(r"[a-z0-9-]{2,32}",slug) or not isinstance(name,str) or not name.strip() or mode not in ("open","invite_only"): core.fail(400,"invalid workspace")
    uid=req["user"]["id"]; c=core.db()
    try:
        with core.tx(c):
            t=core.now(); c.execute("INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)",(slug,name,uid,mode,t)); wid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(wid,uid,"owner",t))
            c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,0,0,'',0,?,?)",(wid,"general",uid,t)); cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
            w=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone(); q=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
        return web.json_response({"workspace":core.ws_obj(w),"general_channel":core.channel_obj(q)},status=201)
    except Exception as e:
        if "UNIQUE" in str(e): core.fail(409,"workspace exists")
        raise
    finally: c.close()
@routes.get("/api/workspaces")
async def listing(req):
    c=core.db(); rows=c.execute("SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id",(req["user"]["id"],)).fetchall(); c.close()
    return web.json_response({"workspaces":[core.ws_obj(x) for x in rows]})
@routes.get("/api/workspaces/{slug}/members")
async def members(req):
    c=core.db(); w=ws(c,req.match_info["slug"]); r=member(c,w["id"],req["user"]["id"])
    if not r: c.close(); core.fail(403,"not a member")
    rows=c.execute("SELECT * FROM members WHERE workspace_id=? ORDER BY user_id",(w["id"],)).fetchall(); out=[member_obj(c,w["id"],x) for x in rows]; c.close()
    return web.json_response({"members":out})
@routes.patch("/api/workspaces/{slug}")
async def patch_ws(req):
    b=await core.parse_body(req); c=core.db(); w=ws(c,req.match_info["slug"]); r=member(c,w["id"],req["user"]["id"])
    if not r or r["role"] not in ("owner","admin"): c.close(); core.fail(403,"forbidden")
    vals={}
    if "name" in b:
        if not isinstance(b["name"],str) or not b["name"].strip(): c.close(); core.fail(400,"invalid name")
        vals["name"]=b["name"]
    if "join_mode" in b:
        if b["join_mode"] not in ("open","invite_only"): c.close(); core.fail(400,"invalid join_mode")
        vals["join_mode"]=b["join_mode"]
    with core.tx(c):
        for k,v in vals.items(): c.execute("UPDATE workspaces SET "+k+"=? WHERE id=?",(v,w["id"]))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()
    c.close(); return web.json_response({"workspace":core.ws_obj(w)})
@routes.patch("/api/workspaces/{slug}/members/{user_id:[0-9]+}")
async def patch_member(req):
    b=await core.parse_body(req); role=b.get("role"); c=core.db(); w=ws(c,req.match_info["slug"]); actor=member(c,w["id"],req["user"]["id"]); target=member(c,w["id"],int(req.match_info["user_id"]))
    if not actor or actor["role"] not in ("owner","admin"): c.close(); core.fail(403,"forbidden")
    if role not in ("admin","member","guest"): c.close(); core.fail(400,"invalid role")
    if not target: c.close(); core.fail(404,"member not found")
    if target["role"]=="owner": c.close(); core.fail(403,"cannot change owner")
    if actor["role"]=="admin" and target["role"]=="admin" and target["user_id"]!=actor["user_id"]: c.close(); core.fail(403,"forbidden")
    with core.tx(c): c.execute("UPDATE members SET role=? WHERE workspace_id=? AND user_id=?",(role,w["id"],target["user_id"])); target=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],target["user_id"])).fetchone()
    out=member_obj(c,w["id"],target); c.close(); return web.json_response({"member":out})
@routes.post("/api/workspaces/{slug}/channels")
async def create_channel(req):
    c=core.db(); w=ws(c,req.match_info["slug"]); r=member(c,w["id"],req["user"]["id"])
    b=await core.parse_body(req); priv=b.get("is_private",False)
    if priv is None: priv=False
    if not r or r["role"]=="guest" or (r["role"]=="member" and priv is True):
        c.close(); core.fail(403,"forbidden")
    name=b.get("name"); topic=b.get("topic","")
    if topic is None: topic=""
    if not isinstance(name,str) or not re.fullmatch(r"[a-z0-9-]{1,32}",name) or not isinstance(priv,bool) or not isinstance(topic,str) or len(topic)>250: c.close(); core.fail(400,"invalid channel")
    try:
        with core.tx(c):
            t=core.now(); c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,0,?,0,?,?)",(w["id"],name,int(priv),topic,req["user"]["id"],t)); cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]; c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,req["user"]["id"],t)); q=ch(c,cid)
        return web.json_response({"channel":core.channel_obj(q)},status=201)
    except Exception as e:
        if "UNIQUE" in str(e): core.fail(409,"channel exists")
        raise
    finally: c.close()
@routes.post("/api/channels/{id:[0-9]+}/join")
async def join(req):
    c=core.db(); q=ch(c,int(req.match_info["id"])); w=c.execute("SELECT * FROM workspaces WHERE id=?",(q["workspace_id"],)).fetchone()
    if q["is_archived"]: c.close(); core.fail(423,"channel is archived")
    uid=req["user"]["id"]
    if q["is_dm"]:
        if not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(q["id"],uid)).fetchone(): c.close(); core.fail(403,"forbidden")
        c.close(); return web.json_response({"channel":core.channel_obj(q)})
    r=member(c,w["id"],uid)
    if q["is_private"]:
        if not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(q["id"],uid)).fetchone(): c.close(); core.fail(403,"forbidden")
        c.close(); return web.json_response({"channel":core.channel_obj(q)})
    if not r:
        if w["join_mode"]!="open": c.close(); core.fail(403,"forbidden")
        with core.tx(c):
            c.execute("INSERT INTO members VALUES(?,?,?,?)",(w["id"],uid,"member",core.now()))
        r=member(c,w["id"],uid)
    if r["role"]=="guest": c.close(); core.fail(403,"forbidden")
    with core.tx(c):
        cur=c.execute("INSERT OR IGNORE INTO channel_members VALUES(?,?,?)",(q["id"],uid,core.now()))
        if cur.rowcount:
            u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            core.emit(c,q["id"],"member.joined",{"user_id":uid,"user":core.user_obj(u)})
        q=ch(c,q["id"])
    c.close(); return web.json_response({"channel":core.channel_obj(q)})

def invitation_obj(r):
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":r["expires_at"],"invited_user_id":int(r["invited_user_id"]) if r["invited_user_id"] is not None else None,"created_by":int(r["created_by"]),"created_at":r["created_at"]}

def inv_active(r):
    import datetime
    if not r or r["revoked"] or int(r["uses"]) >= int(r["max_uses"]): return False
    if r["expires_at"] is None: return True
    try: return datetime.datetime.now(datetime.timezone.utc) < datetime.datetime.fromisoformat(r["expires_at"].replace("Z","+00:00"))
    except Exception: return False

@routes.post("/api/workspaces/{slug}/transfer_ownership")
async def transfer(req):
    b=await core.parse_body(req); c=core.db(); w=ws(c,req.match_info["slug"]); actor=member(c,w["id"],req["user"]["id"])
    if not actor or actor["role"]!="owner": c.close(); core.fail(403,"forbidden")
    nid=core.as_id(b.get("new_owner_id"))
    target=member(c,w["id"],nid) if nid else None
    if not target or target["role"]!="admin": c.close(); core.fail(400,"invalid new owner")
    with core.tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w["id"],w["owner_id"]))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w["id"],nid))
        c.execute("UPDATE workspaces SET owner_id=? WHERE id=?",(nid,w["id"]))
        w=c.execute("SELECT * FROM workspaces WHERE id=?",(w["id"],)).fetchone()
        target=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],nid)).fetchone()
    out=member_obj(c,w["id"],target); c.close()
    return web.json_response({"workspace":core.ws_obj(w),"member":out})

@routes.post("/api/workspaces/{slug}/invitations")
async def create_inv(req):
    b=await core.parse_body(req); c=core.db(); w=ws(c,req.match_info["slug"]); actor=member(c,w["id"],req["user"]["id"])
    if not actor or actor["role"] not in ("owner","admin"): c.close(); core.fail(403,"forbidden")
    for k in ("max_uses","expires_in_seconds"):
        if k in b and b[k] is not None and (not core.is_int(b[k]) or (k=="max_uses" and b[k]<1)): c.close(); core.fail(400,"invalid invitation")
    iid=core.as_id(b.get("invited_user_id")) if b.get("invited_user_id") is not None else None
    if b.get("invited_user_id") is not None and iid is None: c.close(); core.fail(400,"invalid invited_user_id")
    iu=c.execute("SELECT * FROM users WHERE id=?",(iid,)).fetchone() if iid else None
    if b.get("invited_username") is not None and not isinstance(b["invited_username"],str): c.close(); core.fail(400,"invalid invited_username")
    un=c.execute("SELECT * FROM users WHERE username=?",(b.get("invited_username"),)).fetchone() if b.get("invited_username") is not None else None
    if (iid and not iu) or (b.get("invited_username") is not None and not un): c.close(); core.fail(404,"user not found")
    if iu and un and iu["id"]!=un["id"]: c.close(); core.fail(400,"conflicting target")
    iid=iu["id"] if iu else (un["id"] if un else None)
    maxu=1 if iid else (b.get("max_uses") if b.get("max_uses") is not None else 1)
    import datetime
    exp=None
    if b.get("expires_in_seconds") is not None:
        exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=b["expires_in_seconds"])).isoformat(timespec="milliseconds").replace("+00:00","Z")
    code=secrets.token_hex(8); t=core.now()
    with core.tx(c): c.execute("INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)",(code,w["id"],req["user"]["id"],iid,maxu,0,exp,t)); r=c.execute("SELECT * FROM invitations WHERE code=?",(code,)).fetchone()
    c.close(); return web.json_response({"invitation":invitation_obj(r)},status=201)

@routes.get("/api/workspaces/{slug}/invitations")
async def list_inv(req):
    c=core.db(); w=ws(c,req.match_info["slug"]); actor=member(c,w["id"],req["user"]["id"])
    if not actor or actor["role"] not in ("owner","admin"): c.close(); core.fail(403,"forbidden")
    rows=[r for r in c.execute("SELECT * FROM invitations WHERE workspace_id=?",(w["id"],)).fetchall() if inv_active(r)]
    c.close(); return web.json_response({"invitations":[invitation_obj(r) for r in rows]})

@routes.delete("/api/workspaces/{slug}/invitations/{code}")
async def revoke(req):
    c=core.db(); w=ws(c,req.match_info["slug"]); actor=member(c,w["id"],req["user"]["id"])
    if not actor or actor["role"] not in ("owner","admin"): c.close(); core.fail(403,"forbidden")
    r=c.execute("SELECT * FROM invitations WHERE code=? AND workspace_id=?",(req.match_info["code"],w["id"])).fetchone()
    if not r: c.close(); core.fail(404,"invitation not found")
    with core.tx(c): c.execute("UPDATE invitations SET revoked=1 WHERE code=?",(r["code"],))
    c.close(); return web.json_response({"deleted":True})

@routes.post("/api/invitations/{code}/accept")
async def accept(req):
    c=core.db(); r=c.execute("SELECT * FROM invitations WHERE code=?",(req.match_info["code"],)).fetchone()
    if not inv_active(r): c.close(); core.fail(404,"invitation not found")
    w=c.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone(); uid=req["user"]["id"]
    if r["invited_user_id"] is not None and r["invited_user_id"]!=uid: c.close(); core.fail(403,"not targeted")
    existing=member(c,w["id"],uid)
    if existing:
        out=member_obj(c,w["id"],existing); c.close()
        return web.json_response({"workspace":core.ws_obj(w),"member":out})
    with core.tx(c):
        cur=c.execute("UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses",(r["code"],))
        if cur.rowcount!=1:
            raise core.Failure(404,"invitation not found")
        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],uid,"member",core.now()))
        m=c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone()
    out=member_obj(c,w["id"],m); c.close(); return web.json_response({"workspace":core.ws_obj(w),"member":out})

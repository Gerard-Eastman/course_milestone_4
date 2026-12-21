from aiohttp import web
import core

routes = web.RouteTableDef()

@routes.get("/api/users/{id}")
async def get_user(request):
    uid=core.as_id(request.match_info["id"])
    if uid is None: core.fail(404,"user not found")
    row=core.user_by_id(uid)
    if not row: core.fail(404,"user not found")
    return web.json_response({"user":core.user_obj(row)})

@routes.patch("/api/users/me")
async def patch_me(request):
    b=await core.parse_body(request); uid=request["user"]["id"]
    allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    vals=[]; args=[]
    for key in allowed:
        if key in b:
            if not isinstance(b[key],str): core.fail(400,"invalid profile field")
            if len(b[key])>500: core.fail(400,"profile field too long")
            vals.append(key+"=?"); args.append(b[key])
    if "timezone" in b:
        if not isinstance(b["timezone"],str) or not b["timezone"]:
            core.fail(400,"invalid timezone")
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(b["timezone"])
        except Exception:
            core.fail(400,"invalid timezone")
    if vals:
        args.append(uid)
        with core.tx() as c: c.execute("UPDATE users SET "+",".join(vals)+" WHERE id=?",args)
    return web.json_response({"user":core.user_obj(core.user_by_id(uid))})

import os, uuid, time, mimetypes

@routes.post("/api/dms")
async def create_dm(request):
    b=await core.parse_body(request); raw_target=b.get("user_id"); target=core.as_id(raw_target); uid=request["user"]["id"]
    if target is None: core.fail(400,"invalid user_id")
    if not core.user_by_id(target): core.fail(404,"user not found")
    if target==uid: core.fail(400,"cannot DM self")
    users=sorted((uid,target))
    row=core.db().execute("SELECT c.id FROM channels c JOIN channel_members a ON a.channel_id=c.id AND a.user_id=? JOIN channel_members b ON b.channel_id=c.id AND b.user_id=? WHERE c.is_dm=1",(users[0],users[1])).fetchone()
    if row: return web.json_response({"channel_id":row["id"]})
    with core.tx() as c:
        t=core.now()
        shared=c.execute("SELECT MIN(a.workspace_id) FROM members a JOIN members b ON b.workspace_id=a.workspace_id WHERE a.user_id=? AND b.user_id=?",(users[0],users[1])).fetchone()[0] or 0
        cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,created_by,created_at) VALUES(?,?,?,?,?,?,?)",(shared,f"dm:{users[0]}:{users[1]}",1,1,"",uid,t))
        cid=cur.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?),(?,?,?)",(cid,uid,t,cid,target,t))
    return web.json_response({"channel_id":cid})

@routes.post("/api/files")
async def upload_file(request):
    if not request.content_type.startswith("multipart/"): core.fail(400,"multipart required")
    form=await request.post(); part=form.get("file")
    if not hasattr(part,"filename") or not part.filename: core.fail(400,"file required")
    raw=part.file.read()
    if len(raw)>10485760: core.fail(413,"file too large")
    with core.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS files (id INTEGER PRIMARY KEY AUTOINCREMENT,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,message_id INTEGER,pos INTEGER,created_at TEXT,path TEXT)")
        t=core.now(); cur=c.execute("INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at,path) VALUES(?,?,?,?,?,?,?,?)",(request["user"]["id"],part.filename,part.content_type or "application/octet-stream",len(raw),None,None,t,""))
        fid=cur.lastrowid
        os.makedirs("/app/data/files",exist_ok=True); path=f"/app/data/files/{fid}"
        with open(path,"wb") as f: f.write(raw)
        c.execute("UPDATE files SET path=? WHERE id=?",(path,fid))
        row=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    return web.json_response({"file":core.file_obj(row)},status=201)

def file_row(fid):
    try:
        r=core.db().execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    except Exception: r=None
    if not r: core.fail(404,"file not found")
    return r

def file_allowed(uid,r):
    if r["uploader_id"]==uid: return True
    return False

@routes.get("/api/files/{id}")
async def get_file(request):
    r=file_row(request.match_info["id"])
    if not file_allowed(request["user"]["id"],r): core.fail(403,"forbidden")
    return web.json_response({"file":{k:r[k] for k in ("id","uploader_id","filename","content_type","size","created_at")}})

@routes.get("/api/files/{id}/download")
async def download_file(request):
    r=file_row(request.match_info["id"])
    if not file_allowed(request["user"]["id"],r): core.fail(403,"forbidden")
    safe="".join(ch if 32 <= ord(ch) <= 126 and ch not in '"\\' else "_" for ch in r["filename"])
    return web.FileResponse(r["path"],headers={"Content-Type":r["content_type"],"Content-Disposition":'attachment; filename="'+safe+'"'})

@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    ws=core.get_ws(request.match_info["slug"])
    if not core.role_of(request["user"]["id"],ws["id"]): core.fail(403,"forbidden")
    core.db().execute("CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER)")
    rows=core.db().execute("SELECT * FROM groups WHERE workspace_id=?",(ws["id"],)).fetchall()
    out=[]
    for r in rows:
        ids=[x[0] for x in core.db().execute("SELECT user_id FROM group_members WHERE group_id=?",(r["id"],)).fetchall()] if core.db().execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='group_members'").fetchone() else []
        out.append({"id":r["id"],"handle":r["handle"],"name":r["name"],"member_user_ids":ids})
    return web.json_response({"groups":out})

@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    ws=core.get_ws(request.match_info["slug"])
    if not core.role_of(request["user"]["id"],ws["id"]): core.fail(403,"forbidden")
    b=await core.parse_body(request); handle=b.get("handle"); name=b.get("name"); ids=b.get("user_ids",[])
    if not isinstance(handle,str) or not handle or not isinstance(name,str) or not isinstance(ids,list): core.fail(400,"invalid group")
    with core.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER)")
        c.execute("CREATE TABLE IF NOT EXISTS group_members (group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id))")
        if c.execute("SELECT 1 FROM groups WHERE workspace_id=? AND handle=?",(ws["id"],handle)).fetchone(): core.fail(409,"group exists")
        cur=c.execute("INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)",(ws["id"],handle,name,request["user"]["id"]))
        gid=cur.lastrowid
        for x in ids:
            if core.user_by_id(core.as_id(x)): c.execute("INSERT OR IGNORE INTO group_members VALUES(?,?)",(gid,core.as_id(x)))
    return web.json_response({"group":{"id":gid,"handle":handle,"name":name,"member_user_ids":[core.as_id(x) for x in ids if core.user_by_id(core.as_id(x))]}},status=201)

@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    ws=core.get_ws(request.match_info["slug"])
    if not core.role_of(request["user"]["id"],ws["id"]): core.fail(403,"forbidden")
    return web.json_response({"error":"not implemented"},status=404)

@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    ws=core.get_ws(request.match_info["slug"])
    if not core.role_of(request["user"]["id"],ws["id"]): core.fail(403,"forbidden")
    core.db().execute("CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER)")
    row=core.db().execute("SELECT id FROM groups WHERE workspace_id=? AND handle=?",(ws["id"],request.match_info["handle"])).fetchone()
    if row:
        with core.tx() as c:
            c.execute("DELETE FROM group_members WHERE group_id=?",(row["id"],))
            c.execute("DELETE FROM groups WHERE id=?",(row["id"],))
    return web.json_response({"deleted":True})

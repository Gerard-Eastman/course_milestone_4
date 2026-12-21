from aiohttp import web
import core, os, re
routes=web.RouteTableDef()
@routes.post("/api/dms")
async def create_dm(req):
    b=await core.parse_body(req); tid=core.as_id(b.get("user_id"))
    if tid is None or tid==req["user"]["id"]: core.fail(400,"invalid user_id")
    c=core.db(); target=c.execute("SELECT * FROM users WHERE id=?",(tid,)).fetchone()
    if not target: c.close(); core.fail(404,"user not found")
    uid=int(req["user"]["id"]); lo,hi=sorted((uid,tid)); name=f"dm:{lo}:{hi}"
    existing=c.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
    if existing: c.close(); return web.json_response({"channel_id":int(existing["id"])})
    shared=c.execute("SELECT MIN(w.id) wid FROM workspaces w JOIN members a ON a.workspace_id=w.id AND a.user_id=? JOIN members b ON b.workspace_id=w.id AND b.user_id=?",(uid,tid)).fetchone()
    wid=int(shared["wid"]) if shared["wid"] is not None else 0
    with core.tx(c):
        t=core.now(); c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,1,1,'',0,?,?)",(wid,name,uid,t)); cid=int(c.execute("SELECT last_insert_rowid()").fetchone()[0])
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t)); c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,tid,t))
    c.close(); return web.json_response({"channel_id":cid})
def safe_name(x):
    return "".join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else "_" for ch in x)
def file_access(c,r,uid):
    if int(r["uploader_id"])==uid: return True
    if r["message_id"] is None: return False
    m=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(r["message_id"],)).fetchone()
    ch=c.execute("SELECT * FROM channels WHERE id=?",(m["channel_id"],)).fetchone() if m else None
    return bool(ch and core.can_access(c,ch,uid))
@routes.post("/api/files")
async def upload(req):
    if "multipart/form-data" not in req.content_type: core.fail(400,"multipart required")
    form=await req.post(); part=form.get("file")
    if not isinstance(part,web.FileField): core.fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760: core.fail(413,"file too large")
    c=core.db(); os.makedirs("/app/data/files",exist_ok=True)
    with core.tx(c):
        t=core.now(); c.execute("INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)",(req["user"]["id"],part.filename,part.content_type or "application/octet-stream",len(data),t)); fid=int(c.execute("SELECT last_insert_rowid()").fetchone()[0])
        with open(f"/app/data/files/{fid}","wb") as out: out.write(data)
        r=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    c.close(); return web.json_response({"file":core.file_obj(r)},status=201)
@routes.get("/api/files/{id:[0-9]+}")
async def get_file(req):
    c=core.db(); r=c.execute("SELECT * FROM files WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: c.close(); core.fail(404,"file not found")
    if not file_access(c,r,req["user"]["id"]): c.close(); core.fail(403,"forbidden")
    out=core.file_obj(r); c.close(); return web.json_response({"file":out})
@routes.get("/api/files/{id:[0-9]+}/download")
async def download(req):
    c=core.db(); r=c.execute("SELECT * FROM files WHERE id=?",(int(req.match_info["id"]),)).fetchone()
    if not r: c.close(); core.fail(404,"file not found")
    if not file_access(c,r,req["user"]["id"]): c.close(); core.fail(403,"forbidden")
    data=open(f"/app/data/files/{r['id']}","rb").read(); ct=r["content_type"]; fn=safe_name(r["filename"]); c.close()
    return web.Response(body=data,headers={"Content-Type":ct,"Content-Disposition":f'attachment; filename="{fn}"'})

import re
def group_obj(c,r):
    ids=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],))]
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],"member_user_ids":ids}
def gw(c,slug):
    r=c.execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not r: core.fail(404,"workspace not found")
    return r
def gm(c,wid,uid):
    return c.execute("SELECT * FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone()
def validate_group(c,wid,b,existing=None):
    h=existing["handle"] if existing else b.get("handle")
    if not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here"): core.fail(400,"invalid handle")
    name=b.get("name",existing["name"] if existing else h)
    if name is None: name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80: core.fail(400,"invalid name")
    ids=b.get("user_ids",None)
    if ids is None: ids=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=?",(existing["id"],))] if existing else []
    if not isinstance(ids,list): core.fail(400,"invalid user_ids")
    out=[]
    for x in ids:
        i=core.as_id(x)
        if i is None or i in out: core.fail(400,"invalid user_ids")
        out.append(i)
    return h,name,out
@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(req):
    c=core.db(); w=gw(c,req.match_info["slug"])
    if not gm(c,w["id"],req["user"]["id"]): c.close(); core.fail(403,"forbidden")
    out=[group_obj(c,r) for r in c.execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],)).fetchall()]; c.close()
    return web.json_response({"groups":out})
@routes.post("/api/workspaces/{slug}/groups")
async def create_group(req):
    b=await core.parse_body(req); c=core.db(); w=gw(c,req.match_info["slug"])
    if not gm(c,w["id"],req["user"]["id"]): c.close(); core.fail(403,"forbidden")
    h,name,ids=validate_group(c,w["id"],b)
    if c.execute("SELECT 1 FROM groups WHERE workspace_id=? AND handle=?",(w["id"],h)).fetchone(): c.close(); core.fail(409,"group exists")
    try:
        with core.tx(c):
            c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],h,name,req["user"]["id"],core.now())); gid=int(c.execute("SELECT last_insert_rowid()").fetchone()[0])
            for i in ids: c.execute("INSERT INTO group_members VALUES(?,?)",(gid,i))
            r=c.execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone()
    except Exception as e:
        if "UNIQUE" in str(e): c.close(); core.fail(409,"group exists")
        raise
    out=group_obj(c,r); c.close(); return web.json_response({"group":out},status=201)
@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(req):
    b=await core.parse_body(req); c=core.db(); w=gw(c,req.match_info["slug"]); r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],req.match_info["handle"])).fetchone()
    if not r: c.close(); core.fail(404,"group not found")
    role=gm(c,w["id"],req["user"]["id"])
    if r["created_by"]!=req["user"]["id"] and (not role or role["role"]!="owner"): c.close(); core.fail(403,"forbidden")
    h,name,ids=validate_group(c,w["id"],b,r)
    with core.tx(c):
        c.execute("UPDATE groups SET name=? WHERE id=?",(name,r["id"])); c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
        for i in ids: c.execute("INSERT INTO group_members VALUES(?,?)",(r["id"],i))
        r=c.execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone()
    out=group_obj(c,r); c.close(); return web.json_response({"group":out})
@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(req):
    c=core.db(); w=gw(c,req.match_info["slug"]); r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],req.match_info["handle"])).fetchone()
    if not r: c.close(); return web.json_response({"deleted":True})
    role=gm(c,w["id"],req["user"]["id"])
    if r["created_by"]!=req["user"]["id"] and (not role or role["role"]!="owner"): c.close(); core.fail(403,"forbidden")
    with core.tx(c): c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],)); c.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    c.close(); return web.json_response({"deleted":True})

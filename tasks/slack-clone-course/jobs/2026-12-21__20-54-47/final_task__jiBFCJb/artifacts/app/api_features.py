from aiohttp import web
import json
from core import getdb, tx, fail, now, as_id, channel_obj, get_ws, role_of, emit_global, user_obj

routes=web.RouteTableDef()

async def body(request):
    try:
        x=json.loads((await request.read() or b"{}").decode())
    except Exception:
        fail(400,"invalid JSON")
    if not isinstance(x,dict):
        fail(400,"body must be an object")
    return x

@routes.post("/api/dms")
async def create_dm(request):
    b=await body(request)
    other=as_id(b.get("user_id"))
    if other is None or other==request["user"]["id"]:
        fail(400,"invalid user_id")
    c=getdb()
    target=c.execute("SELECT id FROM users WHERE id=?",(other,)).fetchone()
    if not target:
        fail(404,"user not found")
    uid=int(request["user"]["id"])
    low,high=sorted((uid,other))
    name=f"dm:{low}:{high}"
    with tx() as c:
        old=c.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
        if old:
            cid=int(old["id"])
        else:
            shared=c.execute("""SELECT MIN(w.id) AS id
                               FROM workspaces w
                               JOIN members a ON a.workspace_id=w.id AND a.user_id=?
                               JOIN members b ON b.workspace_id=w.id AND b.user_id=?""",(uid,other)).fetchone()
            wid=int(shared["id"]) if shared and shared["id"] is not None else 0
            t=now()
            c.execute("""INSERT INTO channels
                (workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",(wid,name,1,1,"",0,uid,t))
            cid=int(c.execute("SELECT last_insert_rowid()").fetchone()[0])
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,other,t))
    return web.json_response({"channel_id":cid})


@routes.post("/api/files")
async def upload_file(request):
    from core import file_obj
    import os
    if not request.content_type.startswith("multipart/form-data"):
        fail(400,"multipart required")
    try:
        form=await request.post()
    except Exception:
        fail(400,"invalid multipart")
    part=form.get("file")
    if not hasattr(part,"filename") or not hasattr(part,"file") or not part.filename:
        fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760:
        fail(413,"file too large")
    ctype=part.content_type or "application/octet-stream"
    t=now()
    with tx() as c:
        c.execute("INSERT INTO files(uploader_id,filename,content_type,size,data,created_at,message_id,pos) VALUES(?,?,?,?,?,?,NULL,NULL)",
                  (request["user"]["id"],part.filename,ctype,len(data),data,t))
        fid=int(c.execute("SELECT last_insert_rowid()").fetchone()[0])
        os.makedirs("/app/data/files",exist_ok=True)
        with open(f"/app/data/files/{fid}","wb") as f: f.write(data)
        r=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    return web.json_response({"file":file_obj(r)},status=201)

@routes.get("/api/files/{id:[0-9]+}")
async def get_file(request):
    from core import file_obj
    c=getdb(); r=c.execute("SELECT * FROM files WHERE id=?",(as_id(request.match_info["id"]),)).fetchone()
    if not r: fail(404,"file not found")
    from core import can_read_file
    if not can_read_file(r,request["user"]["id"],c): fail(403,"forbidden")
    return web.json_response({"file":file_obj(r)})

@routes.get("/api/files/{id:[0-9]+}/download")
async def download_file(request):
    c=getdb(); r=c.execute("SELECT * FROM files WHERE id=?",(as_id(request.match_info["id"]),)).fetchone()
    if not r: fail(404,"file not found")
    from core import can_read_file
    if not can_read_file(r,request["user"]["id"],c): fail(403,"forbidden")
    import os
    path=f"/app/data/files/{r['id']}"
    data=open(path,"rb").read() if os.path.exists(path) else (r["data"] or b"")
    safe="".join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else "_" for ch in r["filename"])
    return web.Response(body=data,headers={"Content-Type":r["content_type"],
        "Content-Disposition":f'attachment; filename="{safe}"'})

def group_obj(c,r):
    ids=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],))]
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],"member_user_ids":ids}

def group_body(b,c,wid):
    import re
    h=b.get("handle")
    if h is not None and (not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here")): fail(400,"invalid handle")
    name=b.get("name")
    if name is not None and (not isinstance(name,str) or not name.strip() or len(name)>80): fail(400,"invalid name")
    ids=b.get("user_ids")
    if ids is not None and not isinstance(ids,list): fail(400,"invalid user_ids")
    out=[]
    for x in (ids or []):
        i=as_id(x)
        if i is None or i<=0 or i in out: fail(400,"invalid user_ids")
        out.append(i)
    return h,(name if name is not None else (h or "")),(out if ids is not None else None)

@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    c=getdb(); w=get_ws(c,request.match_info["slug"])
    if not role_of(c,w["id"],request["user"]["id"]): fail(403,"forbidden")
    return web.json_response({"groups":[group_obj(c,x) for x in c.execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],))]})

@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    c=getdb(); w=get_ws(c,request.match_info["slug"])
    if not role_of(c,w["id"],request["user"]["id"]): fail(403,"forbidden")
    b=await body(request); h,name,ids=group_body(b,c,w["id"])
    if h is None: fail(400,"invalid handle")
    try:
        with tx() as c:
            c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],h,name,request["user"]["id"],now()))
            gid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            for i in ids or []: c.execute("INSERT INTO group_members VALUES(?,?)",(gid,i))
            r=c.execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone()
    except Exception as e:
        if "UNIQUE" in str(e): fail(409,"group exists")
        raise
    return web.json_response({"group":group_obj(c,r)},status=201)

@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    c=getdb(); w=get_ws(c,request.match_info["slug"])
    r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if not r: fail(404,"group not found")
    if r["created_by"]!=request["user"]["id"] and role_of(c,w["id"],request["user"]["id"])!="owner": fail(403,"forbidden")
    b=await body(request); _,name,ids=group_body(dict(b,handle=r["handle"]),c,w["id"])
    with tx() as c:
        if "name" in b: c.execute("UPDATE groups SET name=? WHERE id=?",(name,r["id"]))
        if ids is not None:
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            for i in ids: c.execute("INSERT INTO group_members VALUES(?,?)",(r["id"],i))
        r=c.execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone()
    return web.json_response({"group":group_obj(c,r)})

@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    c=getdb(); w=get_ws(c,request.match_info["slug"])
    r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if r and r["created_by"]!=request["user"]["id"] and role_of(c,w["id"],request["user"]["id"])!="owner": fail(403,"forbidden")
    if r:
        with tx() as c: c.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    return web.json_response({"deleted":True})

@routes.patch("/api/users/me")
async def patch_me(request):
    import json
    from zoneinfo import ZoneInfo
    try: b=json.loads((await request.read() or b"{}").decode())
    except Exception: fail(400,"invalid JSON")
    if not isinstance(b,dict): fail(400,"body must be an object")
    allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    for k in allowed:
        if k in b and not isinstance(b[k],str): fail(400,"invalid profile")
    checks={"display_name":(1,80),"timezone":(1,64),"avatar_url":(0,500),"status_text":(0,100),"status_emoji":(0,64)}
    for k,(lo,hi) in checks.items():
        if k in b:
            if not lo<=len(b[k])<=hi or (k=="display_name" and not b[k].strip()): fail(400,"invalid profile")
            if k=="timezone":
                try: ZoneInfo(b[k])
                except Exception: fail(400,"invalid timezone")
    with tx() as c:
        for k in allowed:
            if k in b: c.execute("UPDATE users SET "+k+"=? WHERE id=?",(b[k],request["user"]["id"]))
        u=c.execute("SELECT * FROM users WHERE id=?",(request["user"]["id"],)).fetchone()
        emit_global(c,{"type":"user.updated","user":user_obj(u)})
    return web.json_response({"user":user_obj(u)})

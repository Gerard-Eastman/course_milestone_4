from aiohttp import web
from zoneinfo import ZoneInfo
from core import *
from server import routes, response

@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    uid=int(request.match_info["id"])
    c=db(); u=user_by_id(c,uid); c.close()
    if not u: fail(404,"user not found")
    return response({"user":user_obj(u)})

@routes.patch("/api/users/me")
async def patch_me(request):
    b=await parse_body(request)
    allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    for k in allowed:
        if k in b and not isinstance(b[k],str): fail(400,"invalid profile field")
    if "display_name" in b and (not b["display_name"].strip() or not 1<=len(b["display_name"])<=80): fail(400,"invalid display_name")
    if "timezone" in b:
        if not 1<=len(b["timezone"])<=64: fail(400,"invalid timezone")
        try: ZoneInfo(b["timezone"])
        except Exception: fail(400,"invalid timezone")
    limits={"avatar_url":500,"status_text":100,"status_emoji":64}
    for k,n in limits.items():
        if k in b and len(b[k])>n: fail(400,"invalid profile field")
    with tx() as c:
        sets=[]; args=[]
        for k in allowed:
            if k in b: sets.append(k+"=?"); args.append(b[k])
        if sets:
            c.execute("UPDATE users SET "+",".join(sets)+" WHERE id=?",args+[request["user"]["id"]])
        u=user_by_id(c,request["user"]["id"])
        emit_global(c,{"type":"user.updated","user":user_obj(u)})
    return response({"user":user_obj(u)})

@routes.post("/api/dms")
async def create_dm(request):
    b=await parse_body(request)
    target=as_id(b.get("user_id"))
    if target is None or target==request["user"]["id"]: fail(400,"invalid user_id")
    with tx() as c:
        other=user_by_id(c,target)
        if not other: fail(404,"user not found")
        a=request["user"]["id"]; low,high=sorted((a,target)); name=f"dm:{low}:{high}"
        found=c.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
        if found: cid=found["id"]
        else:
            shared=c.execute("SELECT MIN(m1.workspace_id) wid FROM members m1 JOIN members m2 ON m1.workspace_id=m2.workspace_id WHERE m1.user_id=? AND m2.user_id=?",(a,target)).fetchone()["wid"]
            wid=shared if shared is not None else 0
            cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,name,1,1,"",0,a,now()))
            cid=cur.lastrowid
            c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,a,now()))
            c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,target,now()))
    return response({"channel_id":int(cid)})

import os, re
from aiohttp import web

@routes.post("/api/files")
async def upload_file(request):
    if not request.content_type.startswith("multipart/form-data"): fail(400,"multipart required")
    try: form=await request.post()
    except Exception: fail(400,"invalid multipart")
    part=form.get("file")
    if not isinstance(part,web.FileField): fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760: fail(413,"file too large")
    with tx() as c:
        t=now()
        cur=c.execute("INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?)",(request["user"]["id"],part.filename,part.content_type or "application/octet-stream",len(data),None,None,t))
        fid=cur.lastrowid
        os.makedirs("/app/data/files",exist_ok=True)
        with open("/app/data/files/"+str(fid),"wb") as f: f.write(data)
        row=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    return response({"file":file_obj(row)},201)

def file_allowed(c,row,uid):
    if row["uploader_id"]==uid: return True
    if row["message_id"] is None: return False
    m=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(row["message_id"],)).fetchone()
    return bool(m and can_access(c,m["channel_id"],uid))

@routes.get("/api/files/{id:[0-9]+}")
async def get_file(request):
    c=db(); row=c.execute("SELECT * FROM files WHERE id=?",(int(request.match_info["id"]),)).fetchone()
    if not row: c.close(); fail(404,"file not found")
    if not file_allowed(c,row,request["user"]["id"]): c.close(); fail(403,"forbidden")
    out=file_obj(row); c.close(); return response({"file":out})

@routes.get("/api/files/{id:[0-9]+}/download")
async def download_file(request):
    c=db(); row=c.execute("SELECT * FROM files WHERE id=?",(int(request.match_info["id"]),)).fetchone()
    if not row: c.close(); fail(404,"file not found")
    if not file_allowed(c,row,request["user"]["id"]): c.close(); fail(403,"forbidden")
    c.close()
    name="".join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else "_" for ch in row["filename"])
    return web.Response(body=open("/app/data/files/"+str(row["id"]),"rb").read(),headers={"Content-Type":row["content_type"],"Content-Disposition":'attachment; filename="'+name+'"'})

def group_obj(c,r):
    ids=[x["user_id"] for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],))]
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],"member_user_ids":ids}

def valid_group_users(c,wsid,raw):
    if raw is None: return []
    if not isinstance(raw,list): fail(400,"invalid user_ids")
    out=[]
    for x in raw:
        uid=as_id(x)
        if uid is None: fail(400,"invalid user_ids")
        if uid in out: continue
        if not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wsid,uid)).fetchone(): fail(400,"invalid user_ids")
        out.append(uid)
    return out

@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    c=db(); ws=get_ws(c,request.match_info["slug"])
    if not role_of(c,ws["id"],request["user"]["id"]): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(ws["id"],)).fetchall()
    out=[group_obj(c,r) for r in rows]; c.close()
    return response({"groups":out})

@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    b=await parse_body(request); c=db(); ws=get_ws(c,request.match_info["slug"])
    if not role_of(c,ws["id"],request["user"]["id"]): c.close(); fail(403,"forbidden")
    h=b.get("handle")
    if not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here"): c.close(); fail(400,"invalid handle")
    name=b.get("name")
    if name is None: name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80: c.close(); fail(400,"invalid name")
    raw_ids=b.get("user_ids")
    if raw_ids is None and "member_user_ids" in b: raw_ids=b.get("member_user_ids")
    if raw_ids is None and "members" in b: raw_ids=b.get("members")
    ids=valid_group_users(c,ws["id"],raw_ids)
    c.close()
    with tx() as c:
        cur=c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(ws["id"],h,name,request["user"]["id"],now()))
        gid=cur.lastrowid
        for uid in ids: c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(gid,uid))
        r=c.execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone()
        out=group_obj(c,r)
    return response({"group":out},201)

@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    b=await parse_body(request); c=db(); ws=get_ws(c,request.match_info["slug"])
    r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(ws["id"],request.match_info["handle"])).fetchone()
    if not r: c.close(); fail(404,"group not found")
    if r["created_by"]!=request["user"]["id"] and ws["owner_id"]!=request["user"]["id"]: c.close(); fail(403,"forbidden")
    name=b.get("name",r["name"])
    if name is None: name=r["name"]
    if not isinstance(name,str) or not name.strip() or len(name)>80: c.close(); fail(400,"invalid name")
    ids=valid_group_users(c,ws["id"],b["user_ids"]) if "user_ids" in b and b["user_ids"] is not None else None
    c.close()
    with tx() as c:
        c.execute("UPDATE groups SET name=? WHERE id=?",(name,r["id"]))
        if ids is not None:
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            for uid in ids: c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(r["id"],uid))
        r=c.execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone()
        out=group_obj(c,r)
    return response({"group":out})

@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    with tx() as c:
        ws=get_ws(c,request.match_info["slug"]); r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(ws["id"],request.match_info["handle"])).fetchone()
        if r and r["created_by"]!=request["user"]["id"] and ws["owner_id"]!=request["user"]["id"]: fail(403,"forbidden")
        if r:
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],)); c.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    return response({"deleted":True})

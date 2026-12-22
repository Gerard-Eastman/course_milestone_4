from aiohttp import web
from core import db, tx, fail, parse_body, now, as_id, user_by_id, file_obj, user_obj, user_obj
routes = web.RouteTableDef()

@routes.post("/api/dms")
async def create_dm(request):
    b=await parse_body(request)
    target=as_id(b.get("user_id"))
    if target is None or target == int(request["user"]["id"]):
        fail(400,"invalid user_id")
    c=db()
    other=user_by_id(c,target)
    if not other:
        c.close()
        fail(404,"user not found")
    me=int(request["user"]["id"])
    low,high=sorted((me,target))
    name=f"dm:{low}:{high}"
    existing=c.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
    if existing:
        cid=int(existing["id"])
        c.close()
        return web.json_response({"channel_id":cid})
    shared=c.execute("""SELECT MIN(w.id) AS id FROM workspaces w
        JOIN members a ON a.workspace_id=w.id AND a.user_id=?
        JOIN members b ON b.workspace_id=w.id AND b.user_id=?""",(me,target)).fetchone()
    wid=int(shared["id"]) if shared["id"] is not None else 0
    with tx(c):
        t=now()
        cur=c.execute("""INSERT INTO channels
            (workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at)
            VALUES(?,?,?,?,?,?,?,?)""",(wid,name,1,1,"",0,me,t))
        cid=cur.lastrowid
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,me,t))
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,target,t))
    c.close()
    return web.json_response({"channel_id":int(cid)})


@routes.post("/api/files")
async def upload_file(request):
    if not request.content_type.startswith("multipart/"):
        fail(400,"multipart required")
    try:
        form=await request.post()
    except Exception:
        fail(400,"invalid multipart")
    part=form.get("file")
    if not isinstance(part,web.FileField):
        fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760:
        fail(413,"file too large")
    import os
    os.makedirs("/app/data/files",exist_ok=True)
    c=db(); t=now(); ct=part.content_type or "application/octet-stream"; fn=part.filename or ""
    with tx(c):
        x=c.execute("INSERT INTO files(uploader_id,filename,content_type,size,content,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?,?)",(int(request["user"]["id"]),fn,ct,len(data),data,None,None,t))
        fid=x.lastrowid
        with open("/app/data/files/"+str(fid),"wb") as f: f.write(data)
    r=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone(); c.close()
    return web.json_response({"file":file_obj(r)},status=201)

@routes.get("/api/files/{id:[0-9]+}")
async def get_file(request):
    c=db(); r=c.execute("SELECT * FROM files WHERE id=?",(int(request.match_info["id"]),)).fetchone()
    if not r: c.close(); fail(404,"file not found")
    from core import can_read_file
    if not can_read_file(c,r,int(request["user"]["id"])):
        c.close(); fail(403,"forbidden")
    out=file_obj(r); c.close(); return web.json_response({"file":out})

@routes.get("/api/files/{id:[0-9]+}/download")
async def download_file(request):
    c=db(); r=c.execute("SELECT * FROM files WHERE id=?",(int(request.match_info["id"]),)).fetchone()
    if not r: c.close(); fail(404,"file not found")
    from core import can_read_file
    if not can_read_file(c,r,int(request["user"]["id"])):
        c.close(); fail(403,"forbidden")
    import os,string
    path="/app/data/files/"+str(r["id"])
    try:
        data=open(path,"rb").read()
    except FileNotFoundError:
        data=b""
    name="".join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else "_" for ch in r["filename"])
    c.close()
    return web.Response(body=data,headers={"Content-Type":r["content_type"],"Content-Disposition":'attachment; filename="'+name+'"'})

import re

def group_obj(c,r):
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],"member_user_ids":[int(x["user_id"]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],)).fetchall()]}

def group_inputs(c,w,b,partial=False):
    if "name" in b and b["name"] is not None and (not isinstance(b["name"],str) or not b["name"].strip() or len(b["name"])>80): fail(400,"invalid name")
    ids=b.get("user_ids")
    if ids is None: return (b.get("name"),None)
    if not isinstance(ids,list): fail(400,"invalid user_ids")
    out=[]
    for v in ids:
        x=as_id(v)
        if x is None or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],x)).fetchone(): fail(400,"invalid user_ids")
        if x not in out: out.append(x)
    return (b.get("name"),out)

@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    c=db(); w=c.execute("SELECT * FROM workspaces WHERE slug=?",(request.match_info["slug"],)).fetchone()
    if not w: c.close(); fail(404,"workspace not found")
    if not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],int(request["user"]["id"]))).fetchone(): c.close(); fail(403,"forbidden")
    rows=c.execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],)).fetchall()
    out=[group_obj(c,r) for r in rows]; c.close(); return web.json_response({"groups":out})

@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    b=await parse_body(request); c=db(); w=c.execute("SELECT * FROM workspaces WHERE slug=?",(request.match_info["slug"],)).fetchone()
    if not w: c.close(); fail(404,"workspace not found")
    if not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],int(request["user"]["id"]))).fetchone(): c.close(); fail(403,"forbidden")
    h=b.get("handle")
    if not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here"): c.close(); fail(400,"invalid handle")
    name,ids=group_inputs(c,w,b); name=name if name is not None else h
    if c.execute("SELECT 1 FROM groups WHERE workspace_id=? AND handle=?",(w["id"],h)).fetchone(): c.close(); fail(409,"group exists")
    with tx(c):
        x=c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],h,name,int(request["user"]["id"]),now())); gid=x.lastrowid
        for x in (ids or []): c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(gid,x))
    r=c.execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone(); out=group_obj(c,r); c.close(); return web.json_response({"group":out},status=201)

@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    b=await parse_body(request); c=db(); w=c.execute("SELECT * FROM workspaces WHERE slug=?",(request.match_info["slug"],)).fetchone()
    if not w: c.close(); fail(404,"workspace not found")
    r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if not r: c.close(); fail(404,"group not found")
    if int(r["created_by"])!=int(request["user"]["id"]) and int(w["owner_id"])!=int(request["user"]["id"]): c.close(); fail(403,"forbidden")
    name,ids=group_inputs(c,w,b,True)
    with tx(c):
        if "name" in b and b["name"] is not None: c.execute("UPDATE groups SET name=? WHERE id=?",(name,r["id"]))
        if ids is not None:
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            for x in ids: c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(r["id"],x))
    r=c.execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone(); out=group_obj(c,r); c.close(); return web.json_response({"group":out})

@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    c=db(); w=c.execute("SELECT * FROM workspaces WHERE slug=?",(request.match_info["slug"],)).fetchone()
    if not w: c.close(); fail(404,"workspace not found")
    r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if r and int(r["created_by"])!=int(request["user"]["id"]) and int(w["owner_id"])!=int(request["user"]["id"]): c.close(); fail(403,"forbidden")
    if r:
        with tx(c):
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],)); c.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    c.close(); return web.json_response({"deleted":True})

@routes.patch("/api/users/me")
async def patch_me(request):
    from zoneinfo import ZoneInfo
    from core import emit_global
    b=await parse_body(request); allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    current=request["user"]
    vals={}
    limits={"avatar_url":500,"status_text":100,"status_emoji":64}
    for k in allowed:
        if k not in b: continue
        v=b[k]
        if not isinstance(v,str): fail(400,"invalid profile")
        if k=="display_name" and (not v.strip() or not 1<=len(v)<=80): fail(400,"invalid profile")
        if k in limits and len(v)>limits[k]: fail(400,"invalid profile")
        if k=="timezone":
            if not 1<=len(v)<=64: fail(400,"invalid timezone")
            try: ZoneInfo(v)
            except Exception: fail(400,"invalid timezone")
        vals[k]=v
    with tx() as c:
        if vals:
            sets=", ".join(k+"=?" for k in vals)
            c.execute("UPDATE users SET "+sets+" WHERE id=?",tuple(vals.values())+(int(current["id"]),))
        r=c.execute("SELECT * FROM users WHERE id=?",(int(current["id"]),)).fetchone()
        emit_global(c,{"type":"user.updated","user":user_obj(r)})
    return web.json_response({"user":user_obj(r)})

from aiohttp import web
from core import db, tx, fail, parse_body, user_obj, now, as_id, file_obj, can_access, get_channel

routes = web.RouteTableDef()

@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    uid=int(request.match_info["id"]); c=db()
    u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    c.close()
    if not u: fail(404,"user not found")
    return web.json_response({"user":user_obj(u)})

@routes.patch("/api/users/me")
async def patch_me(request):
    b=await parse_body(request); allowed={"display_name","timezone","avatar_url","status_text","status_emoji"}
    if any(k not in allowed for k in b): fail(400,"invalid profile field")
    uid=request["user"]["id"]
    for k,v in b.items():
        if not isinstance(v,str) or len(v)>250: fail(400,"invalid profile field")
    if "timezone" in b:
        import zoneinfo
        try: zoneinfo.ZoneInfo(b["timezone"])
        except Exception: fail(400,"invalid timezone")
    c=db()
    with tx(c):
        for k,v in b.items(): c.execute(f"UPDATE users SET {k}=? WHERE id=?",(v,uid))
    u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone(); c.close()
    return web.json_response({"user":user_obj(u)})


@routes.post("/api/dms")
async def create_dm(request):
    b=await parse_body(request); raw=b.get("user_id"); uid=request["user"]["id"]; other=as_id(raw)
    if other is None or other==uid: fail(400,"invalid user_id")
    c=db(); u=c.execute("SELECT id FROM users WHERE id=?",(other,)).fetchone()
    if not u: c.close(); fail(404,"user not found")
    low,high=sorted((uid,other)); name=f"dm:{low}:{high}"
    with tx(c):
        ch=c.execute("SELECT * FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
        if not ch:
            wsp=c.execute("""SELECT MIN(a.workspace_id) FROM members a JOIN members b
                             ON a.workspace_id=b.workspace_id
                             WHERE a.user_id=? AND b.user_id=?""",(uid,other)).fetchone()[0]
            wsp=int(wsp) if wsp is not None else 0
            cid=c.execute("""INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",(wsp,name,1,1,"",0,uid,now())).lastrowid
            t=now()
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
            c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,other,t))
        else: cid=ch["id"]
    c.close(); return web.json_response({"channel_id":int(cid)})

@routes.post("/api/files")
async def upload_file(request):
    if "multipart/form-data" not in request.content_type:
        fail(400,"multipart required")
    form=await request.post(); part=form.get("file")
    if not isinstance(part, web.FileField): fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760: fail(413,"file too large")
    import os
    os.makedirs("/app/data/files",exist_ok=True)
    c=db()
    with tx(c):
        cur=c.execute("""INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at)
                         VALUES(?,?,?,?,?,?,?)""",(request["user"]["id"],part.filename,
                         part.content_type or "application/octet-stream",len(data),None,None,now()))
        fid=cur.lastrowid
        with open(f"/app/data/files/{fid}","wb") as out: out.write(data)
    r=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone(); c.close()
    return web.json_response({"file":file_obj(r)},status=201)

def file_row(c, fid):
    r=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    if not r: fail(404,"file not found")
    return r

def file_allowed(c,r,uid):
    if r["uploader_id"]==uid: return True
    if r["message_id"] is None: return False
    m=c.execute("SELECT channel_id FROM messages WHERE id=?",(r["message_id"],)).fetchone()
    return bool(m and can_access(c,m["channel_id"],uid))

@routes.get("/api/files/{id:[0-9]+}")
async def get_file(request):
    c=db(); r=file_row(c,int(request.match_info["id"]))
    if not file_allowed(c,r,request["user"]["id"]): c.close(); fail(403,"forbidden")
    out=file_obj(r); c.close(); return web.json_response({"file":out})

@routes.get("/api/files/{id:[0-9]+}/download")
async def download_file(request):
    c=db(); r=file_row(c,int(request.match_info["id"]))
    if not file_allowed(c,r,request["user"]["id"]): c.close(); fail(403,"forbidden")
    c.close()
    safe="".join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else "_" for ch in r["filename"])
    try: data=open(f"/app/data/files/{r['id']}","rb").read()
    except FileNotFoundError: fail(404,"file not found")
    return web.Response(body=data,headers={"Content-Type":r["content_type"],
        "Content-Disposition":f'attachment; filename="{safe}"'})

def group_obj(c,r):
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],
            "member_user_ids":[int(x["user_id"]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],))]}

def group_ws(c,slug,uid):
    w=c.execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not w: fail(404,"workspace not found")
    if not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],uid)).fetchone(): fail(403,"forbidden")
    return w

@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    c=db(); w=group_ws(c,request.match_info["slug"],request["user"]["id"])
    out=[group_obj(c,r) for r in c.execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],))]
    c.close(); return web.json_response({"groups":out})

@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    c=db(); w=group_ws(c,request.match_info["slug"],request["user"]["id"]); b=await parse_body(request)
    h=b.get("handle"); name=b.get("name")
    import re
    if not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here"): c.close(); fail(400,"invalid handle")
    if name is None: name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80: c.close(); fail(400,"invalid name")
    ids=b.get("user_ids") or []
    if not isinstance(ids,list): c.close(); fail(400,"invalid user_ids")
    ids2=[]
    for x in ids:
        x=as_id(x)
        if x is None or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],x)).fetchone(): c.close(); fail(400,"invalid user_ids")
        if x not in ids2:
            ids2.append(x)
    with tx(c):
        gid=c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],h,name,request["user"]["id"],now())).lastrowid
        for x in ids2: c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(gid,x))
    r=c.execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone(); out=group_obj(c,r); c.close()
    return web.json_response({"group":out},status=201)

@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    c=db(); w=group_ws(c,request.match_info["slug"],request["user"]["id"]); r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if not r: c.close(); fail(404,"group not found")
    if r["created_by"]!=request["user"]["id"] and w["owner_id"]!=request["user"]["id"]: c.close(); fail(403,"forbidden")
    b=await parse_body(request)
    if "name" in b and (not isinstance(b["name"],str) or not b["name"].strip() or len(b["name"])>80): c.close(); fail(400,"invalid name")
    with tx(c):
        if "name" in b: c.execute("UPDATE groups SET name=? WHERE id=?",(b["name"],r["id"]))
        if "user_ids" in b:
            ids=b["user_ids"]
            if not isinstance(ids,list): fail(400,"invalid user_ids")
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            seen=[]
            for x in ids:
                x=as_id(x)
                if x is None or x in seen or not c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(w["id"],x)).fetchone(): fail(400,"invalid user_ids")
                seen.append(x)
                c.execute("INSERT OR IGNORE INTO group_members(group_id,user_id) VALUES(?,?)",(r["id"],x))
    r=c.execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone(); out=group_obj(c,r); c.close(); return web.json_response({"group":out})

@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    c=db(); w=group_ws(c,request.match_info["slug"],request["user"]["id"]); r=c.execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if r and r["created_by"]!=request["user"]["id"] and w["owner_id"]!=request["user"]["id"]: c.close(); fail(403,"forbidden")
    if r:
        with tx(c): c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],)); c.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    c.close(); return web.json_response({"deleted":True})

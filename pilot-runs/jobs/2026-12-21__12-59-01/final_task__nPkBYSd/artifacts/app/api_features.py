from aiohttp import web
from core import _CONN, tx, now, parse_body, fail, as_id, user_by_id, role_of, is_ch_member
routes=web.RouteTableDef()

@routes.post("/api/dms")
async def create_dm(request):
    b=await parse_body(request)
    if "user_id" not in b:
        fail(400,"user_id required")
    target=as_id(b.get("user_id"))
    if target is None:
        fail(400,"invalid user_id")
    uid=request["user"]["id"]
    if target==uid:
        fail(400,"cannot DM yourself")
    if not user_by_id(target):
        fail(404,"user not found")
    low,high=sorted((uid,target))
    name=f"dm:{low}:{high}"
    existing=_CONN.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
    if existing:
        return web.json_response({"channel_id":existing["id"]})
    shared=_CONN.execute(
        "SELECT MIN(w.id) AS id FROM workspaces w "
        "JOIN members a ON a.workspace_id=w.id AND a.user_id=? "
        "JOIN members b ON b.workspace_id=w.id AND b.user_id=?",
        (uid,target)).fetchone()["id"]
    wid=int(shared) if shared is not None else 0
    t=now()
    with tx() as c:
        c.execute(
            "INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (wid,name,1,1,"",0,uid,t))
        cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,target,t))
    return web.json_response({"channel_id":cid})

import os, re
from aiohttp import web
from core import _CONN, tx, now, fail, as_id, file_obj, can_access, get_channel

@routes.post("/api/files")
async def upload_file(request):
    if not request.content_type.startswith("multipart/form-data"):
        fail(400,"multipart required")
    try: form=await request.post()
    except Exception: fail(400,"invalid multipart")
    part=form.get("file")
    if not isinstance(part,web.FileField) or not part.filename:
        fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760: fail(413,"file too large")
    ctype=part.content_type or "application/octet-stream"
    os.makedirs("/app/data/files",exist_ok=True)
    t=now()
    with tx() as db:
        db.execute("INSERT INTO files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?,?)",(request["user"]["id"],part.filename,ctype,len(data),data,None,None,t))
        fid=db.execute("SELECT last_insert_rowid()").fetchone()[0]
        with open(f"/app/data/files/{fid}","wb") as f: f.write(data)
    return web.json_response({"file":file_obj(_CONN.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone())},status=201)

def file_row(fid):
    r=_CONN.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    if not r: fail(404,"file not found")
    return r

def file_allowed(row,uid):
    if row["uploader_id"]==uid:return True
    if row["message_id"] is None:return False
    m=_CONN.execute("SELECT channel_id FROM messages WHERE id=?",(row["message_id"],)).fetchone()
    return bool(m and can_access(uid,m["channel_id"]))

def check_file_access(row,uid):
    if not file_allowed(row,uid): fail(403,"forbidden")

@routes.get("/api/files/{id}")
async def get_file(request):
    row=file_row(as_id(request.match_info["id"]))
    check_file_access(row,request["user"]["id"])
    return web.json_response({"file":file_obj(row)})

@routes.get("/api/files/{id}/download")
async def download_file(request):
    row=file_row(as_id(request.match_info["id"]))
    check_file_access(row,request["user"]["id"])
    path=f"/app/data/files/{row['id']}"
    data=open(path,"rb").read() if os.path.exists(path) else row["data"]
    safe="".join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else "_" for ch in row["filename"])
    return web.Response(body=data,headers={"Content-Type":row["content_type"],"Content-Disposition":f'attachment; filename="{safe}"'})

import re
from core import get_ws, role_of, member_obj, user_obj, emit_global

def group_obj(row):
    ids=[r["user_id"] for r in _CONN.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(row["id"],))]
    return {"id":row["id"],"handle":row["handle"],"name":row["name"],"member_user_ids":ids}

def _group_input(b, wid, current=None):
    if "name" in b and b["name"] is not None:
        if not isinstance(b["name"],str) or not b["name"].strip() or len(b["name"])>80: fail(400,"invalid name")
        name=b["name"]
    else: name=current["name"] if current else b.get("handle","")
    if "user_ids" in b and b["user_ids"] is not None:
        ids=b["user_ids"]
        if not isinstance(ids,list): fail(400,"invalid user_ids")
        seen=set(); out=[]
        for x in ids:
            x=as_id(x)
            if x is None: fail(400,"invalid user_ids")
            if x in seen: continue
            if not _CONN.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wid,x)).fetchone(): fail(400,"invalid user_ids")
            seen.add(x); out.append(x)
        return name,out
    return name,None

@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    w=get_ws(request.match_info["slug"])
    if not role_of(request["user"]["id"],w["id"]): fail(403,"forbidden")
    rows=_CONN.execute("SELECT * FROM groups_tbl WHERE workspace_id=? ORDER BY id",(w["id"],)).fetchall()
    return web.json_response({"groups":[group_obj(r) for r in rows]})

@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if not role_of(uid,w["id"]): fail(403,"forbidden")
    b=await parse_body(request); h=b.get("handle")
    if not isinstance(h,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",h) or h in ("channel","here"): fail(400,"invalid handle")
    name,ids=_group_input(b,w["id"])
    if _CONN.execute("SELECT 1 FROM groups_tbl WHERE workspace_id=? AND handle=?",(w["id"],h)).fetchone(): fail(409,"group exists")
    t=now()
    with tx() as db:
        db.execute("INSERT INTO groups_tbl(workspace_id,handle,name,creator_id,created_at) VALUES(?,?,?,?,?)",(w["id"],h,name,uid,t))
        gid=db.execute("SELECT last_insert_rowid()").fetchone()[0]
        for x in ids or []: db.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(gid,x))
    return web.json_response({"group":group_obj(_CONN.execute("SELECT * FROM groups_tbl WHERE id=?",(gid,)).fetchone())},status=201)

@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    g=_CONN.execute("SELECT * FROM groups_tbl WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if not g: fail(404,"group not found")
    if g["creator_id"]!=uid and w["owner_id"]!=uid: fail(403,"forbidden")
    b=await parse_body(request); name,ids=_group_input(b,w["id"],g)
    with tx() as db:
        db.execute("UPDATE groups_tbl SET name=? WHERE id=?",(name,g["id"]))
        if ids is not None:
            db.execute("DELETE FROM group_members WHERE group_id=?",(g["id"],))
            for x in ids: db.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(g["id"],x))
    return web.json_response({"group":group_obj(_CONN.execute("SELECT * FROM groups_tbl WHERE id=?",(g["id"],)).fetchone())})

@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    g=_CONN.execute("SELECT * FROM groups_tbl WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if not g: return web.json_response({"deleted":True})
    if g["creator_id"]!=uid and w["owner_id"]!=uid: fail(403,"forbidden")
    with tx() as db:
        db.execute("DELETE FROM group_members WHERE group_id=?",(g["id"],))
        db.execute("DELETE FROM groups_tbl WHERE id=?",(g["id"],))
    return web.json_response({"deleted":True})


@routes.patch("/api/users/me")
async def patch_me(request):
    b=await parse_body(request)
    allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    vals={}
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str): fail(400,"profile fields must be strings")
            if k=="display_name" and (not 1<=len(v)<=80 or not v.strip()): fail(400,"invalid display_name")
            if k=="timezone":
                if not 1<=len(v)<=64: fail(400,"invalid timezone")
                try:
                    from zoneinfo import ZoneInfo
                    ZoneInfo(v)
                except Exception: fail(400,"invalid timezone")
            if k=="avatar_url" and len(v)>500: fail(400,"invalid avatar_url")
            if k=="status_text" and len(v)>100: fail(400,"invalid status_text")
            if k=="status_emoji" and len(v)>64: fail(400,"invalid status_emoji")
            vals[k]=v
    uid=request["user"]["id"]
    with tx() as c:
        if vals:
            sql="UPDATE users SET "+",".join(k+"=?" for k in vals)+" WHERE id=?"
            c.execute(sql,tuple(vals.values())+(uid,))
        u=user_obj(c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone())
        emit_global(c,{"type":"user.updated","user":u})
    return web.json_response({"user":u})

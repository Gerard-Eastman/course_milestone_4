import os
from aiohttp import web
from core import *
from server import routes, json_response
@routes.post("/api/dms")
async def create_dm(request):
    b=parse_body(request); raw=b.get("user_id"); uid=request["user"]["id"]; other=as_id(raw)
    if other is None or other==uid: fail(400,"invalid user_id")
    target=user_by_id(other)
    if not target: fail(404,"user not found")
    low,high=sorted((uid,other)); name=f"dm:{low}:{high}"
    existing=db().execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
    if existing: return json_response({"channel_id":existing["id"]})
    with tx() as c:
        existing=c.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
        if existing: cid=existing["id"]
        else:
            shared=c.execute("SELECT MIN(a.workspace_id) wid FROM members a JOIN members b ON a.workspace_id=b.workspace_id WHERE a.user_id=? AND b.user_id=?",(uid,other)).fetchone()
            wid=shared["wid"] if shared["wid"] is not None else 0
            c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",(wid,name,1,1,"",0,uid,now()))
            cid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
            c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,now()))
            c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,other,now()))
    return json_response({"channel_id":cid})

@routes.post("/api/files")
async def upload_file(request):
    if not request.content_type.startswith("multipart/form-data"): fail(400,"multipart required")
    try: form=await request.post()
    except Exception: fail(400,"invalid multipart")
    f=form.get("file")
    if not isinstance(f,web.FileField) or not getattr(f,"filename",None): fail(400,"file required")
    data=f.file.read()
    if len(data)>10485760: fail(413,"file too large")
    ctype=f.content_type or "application/octet-stream"; filename=f.filename; uid=request["user"]["id"]; created=now()
    os.makedirs("/app/data/files",exist_ok=True)
    with tx() as x:
        x.execute("INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?)",(uid,filename,ctype,len(data),None,None,created))
        fid=x.execute("SELECT last_insert_rowid()").fetchone()[0]
        with open(f"/app/data/files/{fid}","wb") as out: out.write(data)
    return json_response({"file":file_obj(db().execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone())},201)
@routes.get("/api/files/{id}")
async def get_file(request):
    fid=as_id(request.match_info["id"])
    if fid is None: fail(404,"file not found")
    r=db().execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    if not r: fail(404,"file not found")
    if not can_read_file(r,request["user"]["id"]): fail(403,"forbidden")
    return json_response({"file":file_obj(r)})
@routes.get("/api/files/{id}/download")
async def download_file(request):
    fid=as_id(request.match_info["id"])
    if fid is None: fail(404,"file not found")
    r=db().execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
    if not r: fail(404,"file not found")
    if not can_read_file(r,request["user"]["id"]): fail(403,"forbidden")
    name="".join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else "_" for ch in r["filename"])
    try: data=open(f"/app/data/files/{fid}","rb").read()
    except FileNotFoundError: fail(404,"file not found")
    return web.Response(body=data,headers={"Content-Type":r["content_type"],"Content-Disposition":f'attachment; filename="{name}"'})
import re
def group_obj(r):
    ids=[x["user_id"] for x in db().execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],)).fetchall()]
    return {"id":r["id"],"handle":r["handle"],"name":r["name"],"member_user_ids":ids}
def group_input(b,wid):
    handle=b.get("handle")
    if not isinstance(handle,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",handle) or handle in ("channel","here"): fail(400,"invalid handle")
    name=b.get("name")
    if name is None: name=handle
    if not isinstance(name,str) or not name.strip() or len(name)>80: fail(400,"invalid name")
    raw=b.get("user_ids")
    if raw is None: raw=[]
    if not isinstance(raw,list): fail(400,"invalid user_ids")
    ids=[]
    for value in raw:
        x=as_id(value)
        if x is None or x in ids or not db().execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wid,x)).fetchone():
            if x is None or not db().execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(wid,x)).fetchone(): fail(400,"invalid user_ids")
        if x not in ids: ids.append(x)
    return handle,name,ids
@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    w=get_ws(request.match_info["slug"])
    if not role_of(request["user"]["id"],w["id"]): fail(403,"forbidden")
    rows=db().execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],)).fetchall()
    return json_response({"groups":[group_obj(x) for x in rows]})
@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    if not role_of(uid,w["id"]): fail(403,"forbidden")
    b=parse_body(request); handle,name,ids=group_input(b,w["id"])
    with tx() as x:
        try:
            x.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],handle,name,uid,now()))
            gid=x.execute("SELECT last_insert_rowid()").fetchone()[0]
            for member in ids: x.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(gid,member))
        except Exception as e:
            if "UNIQUE" in str(e): fail(409,"group already exists")
            raise
    return json_response({"group":group_obj(db().execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone())},201)
@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    r=db().execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if not r: fail(404,"group not found")
    if r["created_by"]!=uid and w["owner_id"]!=uid: fail(403,"forbidden")
    b=parse_body(request); data={"handle":r["handle"],"name":b.get("name",r["name"]),"user_ids":b.get("user_ids",[x["user_id"] for x in db().execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],)).fetchall()])}
    _,name,ids=group_input(data,w["id"])
    with tx() as x:
        x.execute("UPDATE groups SET name=? WHERE id=?",(name,r["id"]))
        x.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
        for member in ids: x.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(r["id"],member))
    return json_response({"group":group_obj(db().execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone())})
@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    w=get_ws(request.match_info["slug"]); uid=request["user"]["id"]
    r=db().execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if r and r["created_by"]!=uid and w["owner_id"]!=uid: fail(403,"forbidden")
    if r:
        with tx() as x:
            x.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            x.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    return json_response({"deleted":True})
from zoneinfo import ZoneInfo
@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    uid=as_id(request.match_info["id"]); r=user_by_id(uid)
    if not r: fail(404,"user not found")
    return json_response({"user":user_obj(r)})
@routes.patch("/api/users/me")
async def patch_me(request):
    b=parse_body(request); allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    vals={}
    for key in allowed:
        if key in b and not isinstance(b[key],str): fail(400,"invalid profile")
        if key in b: vals[key]=b[key]
    if "display_name" in vals and (not vals["display_name"].strip() or not 1<=len(vals["display_name"])<=80): fail(400,"invalid display_name")
    if "status_text" in vals and len(vals["status_text"])>100: fail(400,"invalid status_text")
    if "status_emoji" in vals and len(vals["status_emoji"])>64: fail(400,"invalid status_emoji")
    if "avatar_url" in vals and len(vals["avatar_url"])>500: fail(400,"invalid avatar_url")
    if "timezone" in vals:
        if not 1<=len(vals["timezone"])<=64:
            fail(400,"invalid timezone")
        try: ZoneInfo(vals["timezone"])
        except Exception: fail(400,"invalid timezone")
    uid=request["user"]["id"]
    with tx() as x:
        if vals:
            cols=", ".join(k+"=?" for k in vals)
            x.execute("UPDATE users SET "+cols+" WHERE id=?",list(vals.values())+[uid])
        updated=user_obj(db().execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone())
        emit_global(x,{"type":"user.updated","user":updated})
    return json_response({"user":user_obj(user_by_id(uid))})

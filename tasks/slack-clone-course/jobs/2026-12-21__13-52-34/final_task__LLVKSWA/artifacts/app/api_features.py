from aiohttp import web
from core import fail, now, tx, db
from core import db, tx, fail, parse_body, now, as_id
routes=web.RouteTableDef()
@routes.post("/api/dms")
async def create_dm(request):
    b=await parse_body(request)
    other=as_id(b.get("user_id"))
    uid=request["user"]["id"]
    if other is None or other==uid: fail(400,"invalid user_id")
    target=db().execute("SELECT id FROM users WHERE id=?",(other,)).fetchone()
    if not target: fail(404,"user not found")
    low,high=sorted((uid,other))
    name=f"dm:{low}:{high}"
    existing=db().execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
    if existing: return web.json_response({"channel_id":existing["id"]})
    shared=db().execute("""SELECT MIN(w.id) AS id FROM workspaces w
        JOIN members a ON a.workspace_id=w.id AND a.user_id=?
        JOIN members b ON b.workspace_id=w.id AND b.user_id=?""",(uid,other)).fetchone()
    wid=shared["id"] if shared["id"] is not None else 0
    t=now()
    with tx() as c:
        existing=c.execute("SELECT id FROM channels WHERE is_dm=1 AND name=?",(name,)).fetchone()
        if existing: cid=existing["id"]
        else:
            cur=c.execute("""INSERT INTO channels
                (workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",(wid,name,1,1,"",0,uid,t))
            cid=cur.lastrowid
            c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,uid,t))
            c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(cid,other,t))
    return web.json_response({"channel_id":cid})
import os, re
from core import file_obj
@routes.post("/api/files")
async def upload_file(request):
    if not request.content_type.startswith("multipart/form-data"): fail(400,"multipart required")
    try: form=await request.post()
    except Exception: fail(400,"invalid multipart")
    part=form.get("file")
    if not hasattr(part,"filename") or not hasattr(part,"file") or not part.filename: fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760: fail(413,"file too large")
    filename=part.filename
    ctype=part.content_type or "application/octet-stream"
    t=now()
    os.makedirs("/app/data/files",exist_ok=True)
    with tx() as c:
        cur=c.execute("INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,NULL,0,?)",(request["user"]["id"],filename,ctype,len(data),t))
        fid=cur.lastrowid
        with open(f"/app/data/files/{fid}","wb") as out: out.write(data)
    return web.json_response({"file":file_obj(db().execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone())},status=201)
@routes.get("/api/files/{id}")
async def get_file(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"file not found")
    r=db().execute("SELECT * FROM files WHERE id=?",(int(raw),)).fetchone()
    if not r: fail(404,"file not found")
    return web.json_response({"file":file_obj(r)})
@routes.get("/api/files/{id}/download")
async def download_file(request):
    raw=request.match_info["id"]
    if not raw.isdigit(): fail(404,"file not found")
    r=db().execute("SELECT * FROM files WHERE id=?",(int(raw),)).fetchone()
    if not r: fail(404,"file not found")
    name=re.sub(r'[^ -~]','_',r["filename"]).replace('"','_').replace("\\","_")
    data=open(f"/app/data/files/{r['id']}","rb").read()
    return web.Response(body=data,headers={"Content-Type":r["content_type"],"Content-Disposition":f'attachment; filename="{name}"'})
import re
from core import get_ws,role_of,user_obj,as_id,emit_global,user_by_id
def group_obj(r):
    return {"id":int(r["id"]),"handle":r["handle"],"name":r["name"],"member_user_ids":[x["user_id"] for x in db().execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(r["id"],)).fetchall()]}
def group_input(b,wid):
    handle=b.get("handle")
    if not isinstance(handle,str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}",handle) or handle in ("channel","here"): fail(400,"invalid handle")
    name=b.get("name",handle)
    if name is None:name=handle
    if not isinstance(name,str) or not name.strip() or len(name)>80: fail(400,"invalid name")
    ids=b.get("user_ids",[])
    if ids is None:ids=[]
    if not isinstance(ids,list):fail(400,f"invalid user_ids type {type(ids).__name__}")
    out=[]
    for x in ids:
        xid=as_id(x)
        if xid is None: fail(400,"invalid user_ids")
        if xid in out: continue
        member=db().execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(int(wid),int(xid))).fetchone()
        if member is None: fail(400,"invalid user_ids")
        out.append(int(xid))
    return handle,name,out
@routes.get("/api/workspaces/{slug}/groups")
async def list_groups(request):
    w=get_ws(request.match_info["slug"])
    if not role_of(request["user"]["id"],w["id"]):fail(403,"forbidden")
    return web.json_response({"groups":[group_obj(x) for x in db().execute("SELECT * FROM groups WHERE workspace_id=? ORDER BY id",(w["id"],)).fetchall()]})
@routes.post("/api/workspaces/{slug}/groups")
async def create_group(request):
    w=get_ws(request.match_info["slug"])
    if not role_of(request["user"]["id"],w["id"]):fail(403,"forbidden")
    b=await parse_body(request); h,n,ids=group_input(b,w["id"])
    t=now()
    with tx() as c:
        cur=c.execute("INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)",(w["id"],h,n,request["user"]["id"],t)); gid=cur.lastrowid
        for x in ids:c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(gid,x))
    return web.json_response({"group":group_obj(db().execute("SELECT * FROM groups WHERE id=?",(gid,)).fetchone())},status=201)
@routes.patch("/api/workspaces/{slug}/groups/{handle}")
async def patch_group(request):
    w=get_ws(request.match_info["slug"]); r=db().execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if not r:fail(404,"group not found")
    if r["created_by"]!=request["user"]["id"] and w["owner_id"]!=request["user"]["id"]:fail(403,"forbidden")
    b=await parse_body(request)
    if "name" in b:
        n=b["name"]
        if n is None or not isinstance(n,str) or not n.strip() or len(n)>80:fail(400,"invalid name")
    else:n=r["name"]
    ids=None
    if "user_ids" in b:
        _,_,ids=group_input({"handle":r["handle"],"name":n,"user_ids":b["user_ids"]},w["id"])
    with tx() as c:
        c.execute("UPDATE groups SET name=? WHERE id=?",(n,r["id"]))
        if ids is not None:
            c.execute("DELETE FROM group_members WHERE group_id=?",(r["id"],))
            for x in ids:c.execute("INSERT INTO group_members(group_id,user_id) VALUES(?,?)",(r["id"],x))
    return web.json_response({"group":group_obj(db().execute("SELECT * FROM groups WHERE id=?",(r["id"],)).fetchone())})
@routes.delete("/api/workspaces/{slug}/groups/{handle}")
async def delete_group(request):
    w=get_ws(request.match_info["slug"]); r=db().execute("SELECT * FROM groups WHERE workspace_id=? AND handle=?",(w["id"],request.match_info["handle"])).fetchone()
    if r and r["created_by"]!=request["user"]["id"] and w["owner_id"]!=request["user"]["id"]:fail(403,"forbidden")
    if r:
        with tx() as c:c.execute("DELETE FROM groups WHERE id=?",(r["id"],))
    return web.json_response({"deleted":True})

from zoneinfo import ZoneInfo
@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    r=user_by_id(int(request.match_info["id"]))
    if not r: fail(404,"user not found")
    return web.json_response({"user":user_obj(r)})
@routes.patch("/api/users/me")
async def patch_me(request):
    b=await parse_body(request)
    allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
    vals={}
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str): fail(400,"invalid profile")
            if k=="display_name" and (not v.strip() or len(v)>80): fail(400,"invalid display_name")
            if k=="timezone" and (len(v)<1 or len(v)>64):
                fail(400,"invalid timezone")
            if k=="timezone":
                try: ZoneInfo(v)
                except Exception: fail(400,"invalid timezone")
            if k=="avatar_url" and len(v)>500: fail(400,"invalid avatar_url")
            if k=="status_text" and len(v)>100: fail(400,"invalid status_text")
            if k=="status_emoji" and len(v)>64: fail(400,"invalid status_emoji")
            vals[k]=v
    uid=request["user"]["id"]
    with tx() as c:
        if vals:
            cols=",".join(k+"=?" for k in vals)
            c.execute("UPDATE users SET "+cols+" WHERE id=?",list(vals.values())+[uid])
        u=user_by_id(uid)
        emit_global(c,{"type":"user.updated","user":user_obj(u)})
    return web.json_response({"user":user_obj(user_by_id(uid))})

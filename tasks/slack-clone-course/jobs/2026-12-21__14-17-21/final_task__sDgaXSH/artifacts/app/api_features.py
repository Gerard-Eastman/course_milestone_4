from aiohttp import web
import os, re
from core import db,tx,fail,now,as_id,file_obj,get_channel,is_ch_member,role_of
from api_messages import access
routes=web.RouteTableDef()
def uid(req): return int(req["user"]["id"])
def can_file(c,r,who):
    if r["uploader_id"]==who: return True
    if r["message_id"] is None: return False
    m=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(r["message_id"],)).fetchone()
    if not m: return False
    access(c,get_channel(c,m["channel_id"]),who)
    return True
@routes.post("/api/files")
async def upload_file(request):
    if not request.content_type.startswith("multipart/form-data"): fail(400,"multipart required")
    try: form=await request.post()
    except Exception: fail(400,"invalid multipart")
    part=form.get("file")
    if not isinstance(part,web.FileField) or not part.filename: fail(400,"file required")
    data=part.file.read()
    if len(data)>10485760: fail(413,"file too large")
    c=db()
    try:
        ct=part.content_type or "application/octet-stream"
        os.makedirs("/app/data/files",exist_ok=True)
        with tx(c):
            x=c.execute("INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)",(uid(request),part.filename,ct,len(data),data,now()))
            fid=x.lastrowid
            with open(f"/app/data/files/{fid}","wb") as f: f.write(data)
        return web.json_response({"file":file_obj(c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone())},status=201)
    finally:c.close()
@routes.get("/api/files/{id:[0-9]+}")
async def get_file(request):
    c=db()
    try:
        r=c.execute("SELECT * FROM files WHERE id=?",(int(request.match_info["id"]),)).fetchone()
        if not r: fail(404,"file not found")
        if not can_file(c,r,uid(request)): fail(403,"forbidden")
        return web.json_response({"file":file_obj(r)})
    finally:c.close()
@routes.get("/api/files/{id:[0-9]+}/download")
async def download_file(request):
    c=db()
    try:
        r=c.execute("SELECT * FROM files WHERE id=?",(int(request.match_info["id"]),)).fetchone()
        if not r: fail(404,"file not found")
        if not can_file(c,r,uid(request)): fail(403,"forbidden")
        path=f"/app/data/files/{r['id']}"
        data=open(path,"rb").read() if os.path.exists(path) else (r["data"] or b"")
        name="".join(ch if 32<=ord(ch)<=126 and ch not in '"\\\\' else "_" for ch in r["filename"])
        return web.Response(body=data,headers={"Content-Type":r["content_type"],"Content-Disposition":f'attachment; filename="{name}"'})
    finally:c.close()

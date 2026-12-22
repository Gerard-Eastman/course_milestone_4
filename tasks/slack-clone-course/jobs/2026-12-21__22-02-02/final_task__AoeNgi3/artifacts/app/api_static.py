import os,re
from aiohttp import web
from server import routes
@routes.get("/static/{name}")
async def static_file(request):
    name=request.match_info["name"]
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*",name): return web.json_response({"error":"not found"},status=404)
    path=os.path.join("/app/static",name)
    if not os.path.isfile(path): return web.json_response({"error":"not found"},status=404)
    typ={".css":"text/css; charset=utf-8",".js":"application/javascript; charset=utf-8",".html":"text/html; charset=utf-8"}.get(os.path.splitext(name)[1],"application/octet-stream")
    return web.Response(body=open(path,"rb").read(),content_type=None,headers={"Content-Type":typ,"Cache-Control":"no-store"})

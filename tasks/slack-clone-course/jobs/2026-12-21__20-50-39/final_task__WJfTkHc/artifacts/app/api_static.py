import os, re
from aiohttp import web
from core import routes

@routes.get("/static/{name:[A-Za-z0-9_-][A-Za-z0-9_.-]*}")
async def static_file(request):
    name=request.match_info["name"]
    path=os.path.join("/app/static",name)
    if not os.path.isfile(path):
        return web.json_response({"error":"not found"},status=404)
    types={".css":"text/css; charset=utf-8",".js":"application/javascript; charset=utf-8",".html":"text/html; charset=utf-8"}
    ctype=types.get(os.path.splitext(name)[1].lower(),"application/octet-stream")
    return web.Response(body=open(path,"rb").read(),content_type=None,headers={"Content-Type":ctype,"Cache-Control":"no-store"})

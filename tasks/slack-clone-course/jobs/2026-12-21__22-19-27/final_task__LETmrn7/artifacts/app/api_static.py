import os, re
from aiohttp import web
routes=web.RouteTableDef()
@routes.get("/static/{name}")
async def static_file(request):
    name=request.match_info["name"]
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*",name):
        return web.json_response({"error":"not found"},status=404)
    path="/app/static/"+name
    if not os.path.isfile(path):
        return web.json_response({"error":"not found"},status=404)
    types={".css":"text/css; charset=utf-8",".js":"application/javascript; charset=utf-8",".html":"text/html; charset=utf-8"}
    return web.Response(text=open(path,encoding="utf-8").read(),content_type=types.get(os.path.splitext(name)[1],"application/octet-stream").split(";")[0],charset="utf-8" if ";" in types.get(os.path.splitext(name)[1],"") else None,headers={"Cache-Control":"no-store"})

from aiohttp import web
import os,re
routes=web.RouteTableDef()
@routes.get("/static/{name}")
async def static_file(request):
    name=request.match_info["name"]
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*",name):
        return web.json_response({"error":"not found"},status=404)
    path="/app/static/"+name
    if not os.path.isfile(path): return web.json_response({"error":"not found"},status=404)
    types={".css":"text/css; charset=utf-8",".js":"application/javascript; charset=utf-8",".html":"text/html; charset=utf-8"}
    return web.Response(body=open(path,"rb").read(),headers={"Content-Type":types.get(os.path.splitext(name)[1],"application/octet-stream"),"Cache-Control":"no-store"})

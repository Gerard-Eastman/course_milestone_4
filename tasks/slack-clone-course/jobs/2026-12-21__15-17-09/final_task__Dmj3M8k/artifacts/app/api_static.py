import os,re,mimetypes
from aiohttp import web
routes=web.RouteTableDef()
@routes.get('/static/{name}')
async def static_file(req):
    n=req.match_info['name']
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',n): return web.json_response({'error':'not found'},status=404)
    p='/app/static/'+n
    if not os.path.isfile(p): return web.json_response({'error':'not found'},status=404)
    ct={'css':'text/css; charset=utf-8','js':'application/javascript; charset=utf-8','html':'text/html; charset=utf-8'}.get(n.rsplit('.',1)[-1],'application/octet-stream')
    return web.Response(text=open(p).read(),content_type=ct.split(';')[0],headers={'Cache-Control':'no-store'})

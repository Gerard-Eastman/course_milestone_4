import os, re
from aiohttp import web
routes=web.RouteTableDef()
@routes.get('/static/{name}')
async def static_file(req):
    name=req.match_info['name']
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',name):
        return web.json_response({'error':'not found'},status=404)
    path='/app/static/'+name
    if not os.path.isfile(path):
        return web.json_response({'error':'not found'},status=404)
    ext=os.path.splitext(name)[1]
    typ={'.css':'text/css; charset=utf-8','.js':'application/javascript; charset=utf-8','.html':'text/html; charset=utf-8'}.get(ext,'application/octet-stream')
    return web.Response(body=open(path,'rb').read(),content_type=typ.split(';')[0],charset='utf-8' if 'charset' in typ else None,headers={'Cache-Control':'no-store'})

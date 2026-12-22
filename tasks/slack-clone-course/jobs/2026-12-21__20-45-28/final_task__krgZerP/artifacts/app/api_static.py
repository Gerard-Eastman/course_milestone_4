from aiohttp import web
import os,re
routes=web.RouteTableDef()
@routes.get('/static/{name}')
async def static_file(request):
    n=request.match_info['name']
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',n): return web.json_response({'error':'not found'},status=404)
    p='/app/static/'+n
    if not os.path.isfile(p): return web.json_response({'error':'not found'},status=404)
    ct={'.css':'text/css; charset=utf-8','.js':'application/javascript; charset=utf-8','.html':'text/html; charset=utf-8'}.get(os.path.splitext(n)[1],'application/octet-stream')
    return web.Response(text=open(p).read(),content_type=ct.split(';')[0],charset='utf-8',headers={'Cache-Control':'no-store'})

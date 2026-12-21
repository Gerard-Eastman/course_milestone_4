import os,re,mimetypes
from aiohttp import web
routes=web.RouteTableDef()
@routes.get('/static/{name}')
async def static_file(r):
 name=r.match_info['name']
 if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',name): return web.json_response({'error':'not found'},status=404)
 path='/app/static/'+name
 if not os.path.isfile(path): return web.json_response({'error':'not found'},status=404)
 ct={'.css':'text/css; charset=utf-8','.js':'application/javascript; charset=utf-8','.html':'text/html; charset=utf-8'}.get(os.path.splitext(name)[1].lower(),'application/octet-stream')
 return web.Response(body=open(path,'rb').read(),content_type=ct.split(';')[0],charset='utf-8' if 'charset' in ct else None,headers={'Cache-Control':'no-store'})

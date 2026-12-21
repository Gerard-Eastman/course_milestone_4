from aiohttp import web
import os,re
routes=web.RouteTableDef()
@routes.get('/static/{name}')
async def static_file(req):
 n=req.match_info['name']
 if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',n): raise web.HTTPNotFound()
 p='/app/static/'+n
 if not os.path.isfile(p): raise web.HTTPNotFound()
 c={'.css':'text/css; charset=utf-8','.js':'application/javascript; charset=utf-8','.html':'text/html; charset=utf-8'}.get(os.path.splitext(n)[1],'application/octet-stream')
 return web.Response(body=open(p,'rb').read(),content_type=c.split(';')[0],charset='utf-8' if ';' in c else None,headers={'Cache-Control':'no-store'})

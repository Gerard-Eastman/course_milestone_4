from aiohttp import web
import core,datetime
from zoneinfo import ZoneInfo
routes=web.RouteTableDef()
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    u=core.user_by_id(int(request.match_info['id']))
    if not u: core.fail(404,'user not found')
    return web.json_response({'user':core.user_obj(u)})
@routes.patch('/api/users/me')
async def patch_me(request):
    b=core.parse_body(await request.read()); uid=request['user']['id']
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    sets=[]; vals=[]
    for k in allowed:
        if k in b:
            if not isinstance(b[k],str) or len(b[k])>250: core.fail(400,'invalid profile field')
            if k=='timezone':
                try: ZoneInfo(b[k])
                except Exception: core.fail(400,'invalid timezone')
            sets.append(k+'=?'); vals.append(b[k])
    if sets:
        with core.tx() as c: c.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',(*vals,uid))
    return web.json_response({'user':core.user_obj(core.user_by_id(uid))})

from aiohttp import web
from zoneinfo import available_timezones
from core import db, tx, body, user_obj, user_by_id, ApiError, now
routes=web.RouteTableDef()

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    r=user_by_id(int(request.match_info['id']))
    if not r: raise ApiError(404,'user not found')
    return web.json_response({'user':user_obj(r)})

@routes.patch('/api/users/me')
async def patch_me(request):
    uid=request['user']['id']; b=await body(request)
    vals={}
    limits={'display_name':80,'status_text':100,'status_emoji':64,'avatar_url':500,'timezone':64}
    for k,n in limits.items():
        if k in b:
            v=b[k]
            if not isinstance(v,str) or len(v)>n: raise ApiError(400,'invalid profile')
            if k=='display_name' and (not v or not v.strip()): raise ApiError(400,'invalid display_name')
            vals[k]=v
    if 'timezone' in vals:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(vals['timezone'])
        except Exception:
            raise ApiError(400,'invalid timezone')
    with tx():
        if vals:
            db.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(uid,))
        u=user_obj(user_by_id(uid))
        db.execute('insert into events(channel_id,event_id,kind,payload) values(0,coalesce((select max(event_id)+1 from events where channel_id=0),1),?,?)',('user.updated',__import__('json').dumps({'type':'user.updated','user':u})))
    return web.json_response({'user':u})

import re, secrets, hashlib
from aiohttp import web
import core
routes=web.RouteTableDef()
def token_for(uid):
    t=secrets.token_urlsafe(32)
    core.CONN.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(t,uid,core.now()))
    return t
@routes.post('/api/auth/register')
async def register(request):
    b=core.parse_body(await request.read())
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u):
        core.fail(400,'invalid username')
    if not isinstance(p,str) or len(p)<8:
        core.fail(400,'invalid password')
    display=b.get('display_name',u)
    if not isinstance(display,str):
        core.fail(400,'invalid display_name')
    salt=secrets.token_bytes(16)
    ph=hashlib.pbkdf2_hmac('sha256',p.encode(),salt,120000)
    with core.tx():
        cur=core.CONN.execute('insert into users(username,display_name,timezone,avatar_url,status_text,status_emoji,password_salt,password_hash,created_at) values(?,?,?,?,?,?,?,?,?)',(u,display,'UTC','','','',salt,ph,core.now()))
        uid=cur.lastrowid
        tok=token_for(uid)
    return web.json_response({'user':core.user_obj(core.user_by_id(uid)),'token':tok},status=201)
@routes.post('/api/auth/login')
async def login(request):
    b=core.parse_body(await request.read())
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str):
        core.fail(400,'invalid credentials')
    r=core.CONN.execute('select * from users where username=?',(u,)).fetchone()
    if not r:
        core.fail(401,'invalid credentials')
    ph=hashlib.pbkdf2_hmac('sha256',p.encode(),r['password_salt'],120000)
    if not secrets.compare_digest(ph,r['password_hash']):
        core.fail(401,'invalid credentials')
    with core.tx():
        tok=token_for(r['id'])
    return web.json_response({'user':core.user_obj(r),'token':tok})
@routes.get('/api/auth/me')
async def me(request):
    return web.json_response({'user':core.user_obj(request['user'])})
from zoneinfo import ZoneInfo
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    uid=core.as_id(request.match_info['id']); u=core.user_by_id(uid)
    if not u: core.fail(404,'user not found')
    return web.json_response({'user':core.user_obj(u)})
@routes.patch('/api/users/me')
async def patch_me(request):
    b=core.parse_body(await request.read())
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    vals={}
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str): core.fail(400,'invalid profile')
            if k=='display_name' and (not v.strip() or len(v)>80): core.fail(400,'invalid display_name')
            if k=='status_text' and len(v)>100: core.fail(400,'invalid status_text')
            if k=='status_emoji' and len(v)>64: core.fail(400,'invalid status_emoji')
            if k=='avatar_url' and len(v)>500: core.fail(400,'invalid avatar_url')
            if k=='timezone':
                if len(v)<1 or len(v)>64: core.fail(400,'invalid timezone')
                try: ZoneInfo(v)
                except Exception: core.fail(400,'invalid timezone')
            vals[k]=v
    uid=request['user']['id']
    with core.tx():
        if vals:
            sets=','.join(k+'=?' for k in vals)
            core.CONN.execute('update users set '+sets+' where id=?',list(vals.values())+[uid])
        u=core.user_by_id(uid)
        core.emit_global({'type':'user.updated','user':core.user_obj(u)})
    return web.json_response({'user':core.user_obj(u)})

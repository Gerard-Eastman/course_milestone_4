import re, hashlib, secrets
from aiohttp import web
from core import *
routes=web.RouteTableDef()
def j(data,status=200): return web.json_response(data,status=status)
@routes.post('/api/auth/register')
async def register(req):
    b=await parse_body(req); un=b.get('username'); pw=b.get('password'); dn=b.get('display_name',un)
    if not isinstance(un,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',un): fail(400,'invalid username')
    if not isinstance(pw,str) or len(pw)<8: fail(400,'invalid password')
    if not isinstance(dn,str): fail(400,'invalid display_name')
    salt=secrets.token_bytes(16); h=hashlib.pbkdf2_hmac('sha256',pw.encode(),salt,120000)
    t=secrets.token_urlsafe(32); ts=now()
    with tx() as c:
        try:
            cur=c.execute('insert into users(username,display_name,password_salt,password_hash,created_at) values(?,?,?,?,?)',(un,dn,salt,h,ts))
            uid=cur.lastrowid; c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(t,uid,ts))
        except Exception: raise
    return j({'user':user_obj(user_by_id(uid)),'token':t},201)
@routes.post('/api/auth/login')
async def login(req):
    b=await parse_body(req); un=b.get('username'); pw=b.get('password')
    if not isinstance(un,str) or not isinstance(pw,str): fail(400,'invalid credentials')
    u=CONN.execute('select * from users where username=?',(un,)).fetchone()
    if not u or not secrets.compare_digest(hashlib.pbkdf2_hmac('sha256',pw.encode(),u['password_salt'],120000),u['password_hash']): fail(401,'invalid credentials')
    t=secrets.token_urlsafe(32)
    with tx() as c:c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(t,u['id'],now()))
    return j({'user':user_obj(u),'token':t})
@routes.get('/api/auth/me')
async def me(req): return j({'user':user_obj(req['user'])})
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    uid=as_id(req.match_info['id']); u=user_by_id(uid)
    if not u: fail(404,'user not found')
    return j({'user':user_obj(u)})

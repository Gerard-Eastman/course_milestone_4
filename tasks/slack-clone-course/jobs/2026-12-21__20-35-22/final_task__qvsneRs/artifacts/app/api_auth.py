import re, hashlib, secrets
from aiohttp import web
from core import db,tx,fail,parse_body,now,user_obj,user_by_id
routes=web.RouteTableDef()
def password_hash(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),120000).hex()
@routes.post('/api/auth/register')
async def register(request):
    b=parse_body(await request.read())
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u): fail(400,'invalid username')
    if not isinstance(p,str) or len(p)<8: fail(400,'invalid password')
    display=b.get('display_name',u)
    if not isinstance(display,str): fail(400,'invalid display_name')
    c=db()
    try:
        with tx(c):
            salt=secrets.token_hex(16); created=now()
            c.execute('insert into users(username,display_name,password_salt,password_hash,created_at) values(?,?,?,?,?)',(u,display,salt,password_hash(p,salt),created))
            uid=c.execute('select last_insert_rowid()').fetchone()[0]
            token=secrets.token_urlsafe(32)
            c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(token,uid,created))
            r=user_by_id(c,uid)
        return web.json_response({'user':user_obj(r),'token':token},status=201)
    finally:c.close()
@routes.post('/api/auth/login')
async def login(request):
    b=parse_body(await request.read())
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid credentials')
    c=db()
    try:
        r=c.execute('select * from users where username=?',(u,)).fetchone()
        if not r or not secrets.compare_digest(password_hash(p,r['password_salt']),r['password_hash']): fail(401,'invalid credentials')
        token=secrets.token_urlsafe(32)
        with tx(c): c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(token,r['id'],now()))
        return web.json_response({'user':user_obj(r),'token':token})
    finally:c.close()
@routes.get('/api/auth/me')
async def me(request): return web.json_response({'user':user_obj(request['user'])})
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    c=db()
    try:
        uid=int(request.match_info['id']); r=user_by_id(c,uid)
        if not r: fail(404,'user not found')
        return web.json_response({'user':user_obj(r)})
    finally:c.close()

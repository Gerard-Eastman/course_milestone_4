import re, hashlib, secrets
from aiohttp import web
from core import db, tx, fail, parse_body, now, user_obj
routes=web.RouteTableDef()
def pw_hash(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),120000).hex()
@routes.post('/api/auth/register')
async def register(request):
    b=parse_body(request)
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8: fail(400,'invalid registration')
    display=b.get('display_name',u)
    if not isinstance(display,str): fail(400,'invalid display_name')
    salt=secrets.token_hex(16); token=secrets.token_urlsafe(32)
    with tx() as c:
        if c.execute('select 1 from users where username=?',(u,)).fetchone(): fail(409,'username exists')
        c.execute('insert into users(username,display_name,password_salt,password_hash,created_at) values(?,?,?,?,?)',(u,display,salt,pw_hash(p,salt),now()))
        uid=c.execute('select last_insert_rowid() id').fetchone()['id']
        c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(token,uid,now()))
        r=c.execute('select * from users where id=?',(uid,)).fetchone()
    return web.json_response({'user':user_obj(r),'token':token},status=201)
@routes.post('/api/auth/login')
async def login(request):
    b=parse_body(request); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid login')
    c=db(); r=c.execute('select * from users where username=?',(u,)).fetchone(); c.close()
    if not r or pw_hash(p,r['password_salt'])!=r['password_hash']: fail(401,'invalid credentials')
    token=secrets.token_urlsafe(32)
    with tx() as c: c.execute('insert into tokens(token,user_id,created_at) values(?,?,?)',(token,r['id'],now()))
    return web.json_response({'user':user_obj(r),'token':token})
@routes.get('/api/auth/me')
async def me(request): return web.json_response({'user':user_obj(request['user'])})

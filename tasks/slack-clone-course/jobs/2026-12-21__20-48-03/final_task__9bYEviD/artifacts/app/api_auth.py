import re,secrets,base64
from core import *
from aiohttp import web
routes=web.RouteTableDef()
@routes.post('/api/auth/register')
async def register(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u): fail(400,'invalid username')
    if not isinstance(p,str) or len(p)<8: fail(400,'invalid password')
    display=b.get('display_name',u)
    if not isinstance(display,str): fail(400,'invalid display_name')
    c=req.app['db']; salt=secrets.token_bytes(16); tok=secrets.token_urlsafe(32)
    try:
        with tx(c):
            c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(u,display,salt,password_hash(p,salt),now()))
            uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(tok,uid,now()))
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'username already exists')
        raise
    return web.json_response({'user':user_obj(user_by_id(c,uid)),'token':tok},status=201)
@routes.post('/api/auth/login')
async def login(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid credentials')
    c=req.app['db']; r=c.execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
    if not r or not secrets.compare_digest(password_hash(p,r['password_salt']),r['password_hash']): fail(401,'invalid credentials')
    tok=secrets.token_urlsafe(32); c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(tok,r['id'],now()))
    return web.json_response({'user':user_obj(r),'token':tok})
@routes.get('/api/auth/me')
async def me(req): return web.json_response({'user':user_obj(req['user'])})

import re, os
from aiohttp import web
from core import db, tx, fail, parse_body, user_obj, token, password_hash
routes=web.RouteTableDef()
@routes.post('/api/auth/register')
async def register(request):
    b=await parse_body(request)
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u): fail(400,'invalid username')
    if not isinstance(p,str) or len(p)<8: fail(400,'invalid password')
    d=b.get('display_name',u)
    if not isinstance(d,str): fail(400,'invalid display_name')
    c=db()
    try:
        with tx(c):
            salt=os.urandom(16)
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(u,d,salt,password_hash(p,salt)))
            uid=cur.lastrowid
            t=token(c,uid)
        r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        return web.json_response({'user':user_obj(r),'token':t},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'username already exists')
        raise
    finally: c.close()
@routes.post('/api/auth/login')
async def login(request):
    b=await parse_body(request)
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid credentials')
    c=db()
    try:
        r=c.execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
        if not r or not isinstance(p,str) or password_hash(p,r['password_salt'])!=r['password_hash']: fail(401,'invalid credentials')
        with tx(c): t=token(c,r['id'])
        return web.json_response({'user':user_obj(r),'token':t})
    finally: c.close()
@routes.get('/api/auth/me')
async def me(request):
    return web.json_response({'user':user_obj(request['user'])})
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    c=db()
    try:
        r=c.execute('SELECT * FROM users WHERE id=?',(int(request.match_info['id']),)).fetchone()
        if not r: fail(404,'user not found')
        return web.json_response({'user':user_obj(r)})
    finally:c.close()

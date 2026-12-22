import re,secrets,hmac
from aiohttp import web
from core import db,tx,fail,parse_body,now,user_obj,hashpw,auth_token,user_by_id
routes=web.RouteTableDef()
@routes.post('/api/auth/register')
async def register(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password'); d=b.get('display_name',u)
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8 or not isinstance(d,str): fail(400,'invalid registration')
    c=db()
    try:
        s,h=hashpw(p); t=secrets.token_urlsafe(32)
        with tx(c):
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(u,d,s,h,now()))
            uid=cur.lastrowid; c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,uid))
        r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        return web.json_response({'user':user_obj(r),'token':t},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'username already exists')
        raise
    finally: c.close()
@routes.post('/api/auth/login')
async def login(req):
    b=await parse_body(req)
    if not isinstance(b.get('username'),str) or not isinstance(b.get('password'),str): fail(400,'invalid login')
    c=db(); r=c.execute('SELECT * FROM users WHERE username=?',(b['username'],)).fetchone()
    if not r or not hmac.compare_digest(hashpw(b['password'],r['password_salt'])[1],r['password_hash']): c.close(); fail(401,'invalid credentials')
    t=secrets.token_urlsafe(32); c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,r['id'])); c.commit(); c.close()
    return web.json_response({'user':user_obj(r),'token':t})
@routes.get('/api/auth/me')
async def me(req): return web.json_response({'user':user_obj(req['user'])})
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    c=db(); r=user_by_id(c,int(req.match_info['id'])); out=user_obj(r); c.close()
    return web.json_response({'user':out})

import re,hashlib,secrets
from aiohttp import web
from core import db,tx,fail,parse_body,now,user_obj
routes=web.RouteTableDef()
def pw_hash(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),120000).hex()
@routes.post('/api/auth/register')
async def register(request):
    b=await parse_body(request); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8: fail(400,'invalid registration')
    salt=secrets.token_hex(16); token=secrets.token_urlsafe(32)
    try:
        with tx() as c:
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(u,b.get('display_name') if isinstance(b.get('display_name'),str) else u,salt,pw_hash(p,salt),now()))
            uid=cur.lastrowid; c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(token,uid))
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'username already exists')
        raise
    return web.json_response({'user':user_obj(db().execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()),'token':token},status=201)
@routes.post('/api/auth/login')
async def login(request):
    b=await parse_body(request); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid login')
    r=db().execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
    if not r or not p or pw_hash(p,r['password_salt'])!=r['password_hash']: fail(401,'invalid credentials')
    token=secrets.token_urlsafe(32)
    with tx() as c:c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(token,r['id']))
    return web.json_response({'user':user_obj(r),'token':token})
@routes.get('/api/auth/me')
async def me(request): return web.json_response({'user':user_obj(request['user'])})
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    r=db().execute('SELECT * FROM users WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r: fail(404,'user not found')
    return web.json_response({'user':user_obj(r)})

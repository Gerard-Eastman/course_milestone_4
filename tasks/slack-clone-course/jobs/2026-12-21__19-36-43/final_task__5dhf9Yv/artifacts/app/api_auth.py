import re, secrets, hashlib
from aiohttp import web
from core import db, tx, now, user_obj, body, ApiError

routes=web.RouteTableDef()

@routes.post('/api/auth/register')
async def register(request):
    b=await body(request); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8:
        raise ApiError(400,'invalid registration')
    display=b.get('display_name',u)
    if not isinstance(display,str): raise ApiError(400,'invalid display_name')
    salt=secrets.token_bytes(16); ph=hashlib.pbkdf2_hmac('sha256',p.encode(),salt,120000)
    token=secrets.token_urlsafe(32)
    try:
        with tx():
            cur=db.execute('insert into users(username,display_name,timezone,avatar_url,status_text,status_emoji,password_salt,password_hash,created_at) values(?,?,?,?,?,?,?,?,?)',(u,display,'UTC','','','',salt,ph,now()))
            uid=cur.lastrowid; db.execute('insert into tokens(token,user_id) values(?,?)',(token,uid))
    except Exception as e:
        if 'UNIQUE' in str(e): raise ApiError(409,'username already exists')
        raise
    return web.json_response({'user':user_obj(db.execute('select * from users where id=?',(uid,)).fetchone()),'token':token},status=201)

@routes.post('/api/auth/login')
async def login(request):
    b=await body(request); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): raise ApiError(400,'invalid login')
    r=db.execute('select * from users where username=?',(u,)).fetchone()
    if not r or not secrets.compare_digest(hashlib.pbkdf2_hmac('sha256',p.encode(),r['password_salt'],120000),r['password_hash']): raise ApiError(401,'invalid credentials')
    token=secrets.token_urlsafe(32)
    with tx(): db.execute('insert into tokens(token,user_id) values(?,?)',(token,r['id']))
    return web.json_response({'user':user_obj(r),'token':token})

@routes.get('/api/auth/me')
async def me(request):
    return web.json_response({'user':user_obj(request['user'])})

import re, secrets
from aiohttp import web
from core import db,tx,parse_body,now,user_obj,token_user,new_token,hashpw,ApiError

routes=web.RouteTableDef()

@routes.post('/api/auth/register')
async def register(request):
    b=await parse_body(request)
    username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',username):
        raise ApiError(400,'invalid username')
    if not isinstance(password,str) or len(password)<8: raise ApiError(400,'invalid password')
    display=b.get('display_name',username)
    if not isinstance(display,str): raise ApiError(400,'invalid display_name')
    salt=secrets.token_bytes(16); ph=hashpw(password,salt); c=db()
    try:
        with tx(c):
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(username,display,salt,ph))
            uid=cur.lastrowid; tok=new_token(); c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(tok,uid))
        return web.json_response({'user':user_obj(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()),'token':tok},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): raise ApiError(409,'username already exists')
        raise
    finally: c.close()

@routes.post('/api/auth/login')
async def login(request):
    b=await parse_body(request); username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not isinstance(password,str): raise ApiError(400,'invalid credentials')
    c=db(); r=c.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
    if not r or hashpw(password,r['password_salt'])!=r['password_hash']: raise ApiError(401,'invalid credentials')
    tok=new_token()
    with tx(c): c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(tok,r['id']))
    c.close(); return web.json_response({'user':user_obj(r),'token':tok})

@routes.get('/api/auth/me')
async def me(request):
    return web.json_response({'user':user_obj(request['user'])})

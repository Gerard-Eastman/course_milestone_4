import re, secrets
from aiohttp import web
import core
routes=web.RouteTableDef()
def bad(msg,status=400):
    raise core.APIError(status,msg)
@routes.post('/api/auth/register')
async def register(request):
    b=await core.parse_body(request)
    username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',username):
        bad('invalid username')
    if not isinstance(password,str) or len(password)<8:
        bad('invalid password')
    display=b.get('display_name',username)
    if not isinstance(display,str): bad('invalid display_name')
    salt,ph=core.hash_password(password)
    token=secrets.token_urlsafe(32)
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(username,display,salt,ph))
            uid=cur.lastrowid
            c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(token,uid))
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    except Exception as e:
        if 'UNIQUE' in str(e): bad('username already exists',409)
        raise
    return web.json_response({'user':core.user_obj(u),'token':token},status=201)
@routes.post('/api/auth/login')
async def login(request):
    b=await core.parse_body(request)
    username=b.get('username'); password=b.get('password')
    if not isinstance(username,str) or not isinstance(password,str):
        bad('invalid credentials')
    u=core.db().execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
    if not u or not core.hash_password(password,bytes(u['password_salt']))[1]==bytes(u['password_hash']):
        bad('invalid credentials',401)
    token=secrets.token_urlsafe(32)
    with core.tx() as c: c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(token,u['id']))
    return web.json_response({'user':core.user_obj(u),'token':token})
@routes.get('/api/auth/me')
async def me(request):
    return web.json_response({'user':core.user_obj(request['user'])})

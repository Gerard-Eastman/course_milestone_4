import re,secrets
from aiohttp import web
import core
routes=web.RouteTableDef()
@routes.post('/api/auth/register')
async def register(request):
    b=core.parse_body(await request.read())
    username=b.get('username'); pw=b.get('password')
    if not isinstance(username,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',username):
        core.fail(400,'invalid username')
    if not isinstance(pw,str) or len(pw)<8: core.fail(400,'invalid password')
    display=b.get('display_name',username)
    if not isinstance(display,str): core.fail(400,'invalid display_name')
    salt,h=core.password(pw)
    token=secrets.token_urlsafe(32)
    try:
        with core.tx() as c:
            t=core.now()
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(username,display,salt,h,t))
            uid=cur.lastrowid
            c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(token,uid,t))
            u=core.user_by_id(uid)
    except Exception as e:
        if 'UNIQUE constraint failed: users.username' in str(e): core.fail(409,'username already exists')
        raise
    return web.json_response({'user':core.user_obj(u),'token':token},status=201)
@routes.post('/api/auth/login')
async def login(request):
    b=core.parse_body(await request.read())
    username=b.get('username'); pw=b.get('password')
    if not isinstance(username,str) or not isinstance(pw,str): core.fail(400,'invalid credentials')
    u=core.db().execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
    if not u: core.fail(401,'invalid credentials')
    _,h=core.password(pw,u['password_salt'])
    if h!=u['password_hash']: core.fail(401,'invalid credentials')
    token=secrets.token_urlsafe(32)
    with core.tx() as c: c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(token,u['id'],core.now()))
    return web.json_response({'user':core.user_obj(u),'token':token})
@routes.get('/api/auth/me')
async def me(request):
    return web.json_response({'user':core.user_obj(request['user'])})

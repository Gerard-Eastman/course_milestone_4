import re, secrets, hashlib
from aiohttp import web
from zoneinfo import ZoneInfo
from core import db, tx, now, parse_body, user_obj
routes=web.RouteTableDef()
def bad(m): raise web.HTTPBadRequest(text='{"error":"'+m+'"}',content_type='application/json')
def register_user(request):
    return None
@routes.post('/api/auth/register')
async def register(request):
    x=parse_body(await request.read())
    u=x.get('username'); p=x.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u): bad('invalid username')
    if not isinstance(p,str) or len(p)<8: bad('invalid password')
    d=x.get('display_name',u)
    if not isinstance(d,str): bad('invalid display_name')
    c=db()
    try:
        salt=secrets.token_hex(16); h=hashlib.sha256((salt+p).encode()).hexdigest(); t=secrets.token_urlsafe(32)
        with tx(c):
            c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(u,d,salt,h))
            uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,uid))
        r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        return web.json_response({'user':user_obj(r),'token':t},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): raise web.HTTPConflict(text='{"error":"username already exists"}',content_type='application/json')
        raise
    finally:c.close()
@routes.post('/api/auth/login')
async def login(request):
    x=parse_body(await request.read()); u=x.get('username'); p=x.get('password')
    if not isinstance(u,str) or not isinstance(p,str): bad('invalid credentials')
    c=db(); r=c.execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
    if not r or hashlib.sha256((r['password_salt']+p).encode()).hexdigest()!=r['password_hash']:
        c.close(); raise web.HTTPUnauthorized(text='{"error":"invalid credentials"}',content_type='application/json')
    t=secrets.token_urlsafe(32)
    with tx(c): c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,r['id']))
    c.close(); return web.json_response({'user':user_obj(r),'token':t})
@routes.get('/api/auth/me')
async def me(request): return web.json_response({'user':user_obj(request['user'])})

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    c=db(); r=c.execute('SELECT * FROM users WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r:
        c.close(); raise web.HTTPNotFound(text='{"error":"not found"}',content_type='application/json')
    o=user_obj(r); c.close(); return web.json_response({'user':o})
@routes.patch('/api/users/me')
async def patch_me(request):
    x=parse_body(await request.read())
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    for k in allowed:
        if k in x and not isinstance(x[k],str): raise web.HTTPBadRequest(text='{"error":"invalid profile"}',content_type='application/json')
    checks=(('display_name',1,80,True),('timezone',1,64,False),('avatar_url',0,500,False),('status_text',0,100,False),('status_emoji',0,64,False))
    for k,lo,hi,nonblank in checks:
        if k in x:
            v=x[k]
            if len(v)<lo or len(v)>hi or (nonblank and not v.strip()): raise web.HTTPBadRequest(text='{"error":"invalid profile"}',content_type='application/json')
            if k=='timezone':
                try: ZoneInfo(v)
                except Exception: raise web.HTTPBadRequest(text='{"error":"invalid timezone"}',content_type='application/json')
    c=db(); uid=request['user']['id']
    sets=[]; vals=[]
    for k in allowed:
        if k in x: sets.append(k+'=?'); vals.append(x[k])
    with tx(c):
        if sets:
            vals.append(uid); c.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',vals)
        r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); o=user_obj(r)
        from core import emit_global
        emit_global(c,{'type':'user.updated','user':o})
    c.close(); return web.json_response({'user':o})

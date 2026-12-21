import re,secrets
from aiohttp import web
from core import db,tx,fail,parse_body,now,user_obj,password_hash,user_by_id
routes=web.RouteTableDef()
@routes.post('/api/auth/register')
async def register(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u) or not isinstance(p,str) or len(p)<8: fail(400,'invalid registration')
    display=b.get('display_name',u)
    if not isinstance(display,str): fail(400,'invalid display_name')
    salt=secrets.token_bytes(16); h=password_hash(p,salt); token=secrets.token_urlsafe(32)
    try:
        with tx() as c:
            cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(u,display,salt,h))
            uid=cur.lastrowid; c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(token,uid))
            row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'username already exists')
        raise
    return web.json_response({'user':user_obj(row),'token':token},status=201)
@routes.post('/api/auth/login')
async def login(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid login')
    r=db().execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
    if not r or password_hash(p,r['password_salt'])!=r['password_hash']: fail(401,'invalid credentials')
    token=secrets.token_urlsafe(32)
    with tx() as c:c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(token,r['id'],))
    return web.json_response({'user':user_obj(r),'token':token})
@routes.get('/api/auth/me')
async def me(req): return web.json_response({'user':user_obj(req['user'])})

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    r=user_by_id(int(req.match_info['id']))
    if not r: fail(404,'user not found')
    return web.json_response({'user':user_obj(r)})

@routes.patch('/api/users/me')
async def patch_me(req):
    b=await parse_body(req)
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    limits={'display_name':80,'timezone':64,'avatar_url':500,'status_text':100,'status_emoji':64}
    if not all(k in allowed for k in b):
        pass
    from zoneinfo import ZoneInfo
    for k in allowed:
        if k not in b: continue
        v=b[k]
        if not isinstance(v,str): fail(400,'invalid profile')
        if k=='display_name' and (not v.strip() or len(v)>80): fail(400,'invalid display_name')
        if k=='timezone':
            if not v or len(v)>64:
                fail(400,'invalid timezone')
            try: ZoneInfo(v)
            except Exception: fail(400,'invalid timezone')
        elif len(v)>limits[k]: fail(400,'invalid profile')
    uid=req['user']['id']
    with tx() as c:
        vals=[]; args=[]
        for k in allowed:
            if k in b: vals.append(k+'=?'); args.append(b[k])
        if vals: c.execute('UPDATE users SET '+','.join(vals)+' WHERE id=?',args+[uid])
        u=user_obj(user_by_id(uid))
        from core import emit_global
        emit_global(c,{'type':'user.updated','user':u})
    return web.json_response({'user':u})

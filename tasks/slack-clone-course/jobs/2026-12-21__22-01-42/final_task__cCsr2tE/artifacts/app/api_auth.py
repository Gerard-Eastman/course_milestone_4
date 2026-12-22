from aiohttp import web
import re, secrets, hashlib, hmac
from core import db,tx,fail,parse_body,now,user_obj,user_by_id,password,token
async def register(req):
    b=await parse_body(req)
    u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u): fail(400,'invalid username')
    if not isinstance(p,str) or len(p)<8: fail(400,'invalid password')
    display=b.get('display_name',u)
    if not isinstance(display,str): fail(400,'invalid display_name')
    c=db()
    try:
        salt,ph=password(p)
        with tx(c):
            cur=c.execute('insert into users(username,display_name,password_salt,password_hash) values(?,?,?,?)',(u,display,salt,ph))
            uid=cur.lastrowid; t=token(); c.execute('insert into tokens(token,user_id) values(?,?)',(t,uid))
        return web.json_response({'user':user_obj(user_by_id(c,uid)),'token':t},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'username already exists')
        raise
    finally: c.close()
async def login(req):
    b=await parse_body(req); u=b.get('username'); p=b.get('password')
    if not isinstance(u,str) or not isinstance(p,str): fail(400,'invalid credentials')
    c=db(); r=c.execute('select * from users where username=?',(u,)).fetchone()
    if not r or not hmac.compare_digest(password(p,r['password_salt'])[1],r['password_hash']): fail(401,'invalid credentials')
    t=token()
    with tx(c): c.execute('insert into tokens(token,user_id) values(?,?)',(t,r['id']))
    c.close(); return web.json_response({'user':user_obj(r),'token':t})
async def me(req):
    return web.json_response({'user':user_obj(req['user'])})
async def get_user(req):
    c=db(); r=user_by_id(c,int(req.match_info['id']))
    if not r: fail(404,'user not found')
    out=user_obj(r); c.close(); return web.json_response({'user':out})

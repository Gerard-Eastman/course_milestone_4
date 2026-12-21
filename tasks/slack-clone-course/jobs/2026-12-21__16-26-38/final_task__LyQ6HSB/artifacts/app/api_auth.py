import re,secrets,hashlib
from aiohttp import web
import core
routes=web.RouteTableDef()
def password_hash(password,salt):
 return hashlib.pbkdf2_hmac('sha256',password.encode(),salt,120000)
@routes.post('/api/auth/register')
async def register(request):
 b=await core.parse_body(request); u=b.get('username'); p=b.get('password')
 if not isinstance(u,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',u): core.fail(400,'invalid username')
 if not isinstance(p,str) or len(p)<8: core.fail(400,'invalid password')
 display=b.get('display_name',u)
 if not isinstance(display,str): core.fail(400,'invalid display_name')
 salt=secrets.token_bytes(16); created=core.now(); token=secrets.token_urlsafe(32)
 with core.tx() as c:
  try:
   cur=c.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(u,display,salt,password_hash(p,salt),created))
   uid=cur.lastrowid
   c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(token,uid,created))
  except Exception as e:
   if 'UNIQUE constraint failed: users.username' in str(e): core.fail(409,'username already exists')
   raise
 return web.json_response({'user':core.user_obj(core.user_by_id(uid)),'token':token},status=201)
@routes.post('/api/auth/login')
async def login(request):
 b=await core.parse_body(request); u=b.get('username'); p=b.get('password')
 if not isinstance(u,str) or not isinstance(p,str): core.fail(400,'invalid credentials')
 r=core.db().execute('SELECT * FROM users WHERE username=?',(u,)).fetchone()
 if not r or not hmac_compare(password_hash(p,r['password_salt']),r['password_hash']): core.fail(401,'invalid credentials')
 token=secrets.token_urlsafe(32)
 with core.tx() as c: c.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(token,r['id'],core.now()))
 return web.json_response({'user':core.user_obj(r),'token':token})
def hmac_compare(a,b):
 import hmac
 return hmac.compare_digest(a,b)
@routes.get('/api/auth/me')
async def me(request):
 return web.json_response({'user':core.user_obj(request['user'])})

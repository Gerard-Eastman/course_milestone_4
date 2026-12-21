import re, hashlib, secrets
from aiohttp import web
from core import _CONN, tx, now, parse_body, fail, user_obj, user_by_id
routes = web.RouteTableDef()
def pw_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000).hex()
@routes.post("/api/auth/register")
async def register(request):
    b=await parse_body(request)
    u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",u): fail(400,"invalid username")
    if not isinstance(p,str) or len(p)<8: fail(400,"invalid password")
    if _CONN.execute("SELECT 1 FROM users WHERE username=?",(u,)).fetchone(): fail(409,"username exists")
    salt=secrets.token_hex(16); t=secrets.token_urlsafe(24)
    with tx() as c:
        c.execute("INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",(u,b.get("display_name") if isinstance(b.get("display_name"),str) else u,salt,pw_hash(p,salt),now()))
        uid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(t,uid,now()))
    return web.json_response({"user":user_obj(_CONN.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()),"token":t},status=201)
@routes.post("/api/auth/login")
async def login(request):
    b=await parse_body(request); u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not isinstance(p,str): fail(400,"invalid credentials")
    r=_CONN.execute("SELECT * FROM users WHERE username=?",(u,)).fetchone()
    if not r or pw_hash(p,r["password_salt"])!=r["password_hash"]: fail(401,"invalid credentials")
    t=secrets.token_urlsafe(24)
    with tx() as c:c.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)",(t,r["id"],now()))
    return web.json_response({"user":user_obj(r),"token":t})
@routes.get("/api/auth/me")
async def me(request): return web.json_response({"user":user_obj(request["user"])})

@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    uid=int(request.match_info["id"])
    r=user_by_id(uid)
    if not r: fail(404,"user not found")
    return web.json_response({"user":user_obj(r)})

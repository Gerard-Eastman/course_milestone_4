import re, secrets, hashlib
from aiohttp import web
from core import db, tx, fail, parse_body, now, user_obj

routes = web.RouteTableDef()

def make_password(p):
    salt = secrets.token_bytes(16)
    return salt, hashlib.pbkdf2_hmac("sha256", p.encode(), salt, 120000)

def check_password(p, salt, digest):
    return hashlib.pbkdf2_hmac("sha256", p.encode(), salt, 120000) == digest

@routes.post("/api/auth/register")
async def register(request):
    b = await parse_body(request)
    u, p = b.get("username"), b.get("password")
    if not isinstance(u,str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",u) or not isinstance(p,str) or len(p)<8:
        fail(400,"invalid registration")
    display = b.get("display_name",u)
    if not isinstance(display,str):
        fail(400,"invalid display_name")
    salt, digest = make_password(p)
    token = secrets.token_urlsafe(32)
    with tx() as c:
        try:
            cur=c.execute("INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",(u,display,salt,digest,now()))
        except Exception:
            fail(409,"username already exists")
        uid=cur.lastrowid
        c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(token,uid))
        r=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    return web.json_response({"user":user_obj(r),"token":token},status=201)

@routes.post("/api/auth/login")
async def login(request):
    b=await parse_body(request)
    u,p=b.get("username"),b.get("password")
    if not isinstance(u,str) or not isinstance(p,str):
        fail(400,"invalid login")
    c=db(); r=c.execute("SELECT * FROM users WHERE username=?",(u,)).fetchone()
    if not r or not check_password(p,r["password_salt"],r["password_hash"]):
        c.close(); fail(401,"invalid credentials")
    token=secrets.token_urlsafe(32); c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(token,r["id"])); c.close()
    return web.json_response({"user":user_obj(r),"token":token})

@routes.get("/api/auth/me")
async def me(request):
    return web.json_response({"user":user_obj(request["user"])})

@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    c=db(); r=c.execute("SELECT * FROM users WHERE id=?",(int(request.match_info["id"]),)).fetchone()
    if not r: c.close(); fail(404,"user not found")
    out=user_obj(r); c.close(); return web.json_response({"user":out})

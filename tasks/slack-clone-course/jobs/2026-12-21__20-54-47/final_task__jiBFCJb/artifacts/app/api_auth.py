import os, re, secrets, hashlib, hmac
from aiohttp import web
from core import getdb, tx, fail, now, user_obj

routes = web.RouteTableDef()

async def body(request):
    try:
        raw = await request.read()
        import json
        obj = json.loads(raw.decode() if raw else "{}")
        if not isinstance(obj, dict): fail(400, "body must be an object")
        return obj
    except ValueError:
        fail(400, "invalid JSON")

def make_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120000)

@routes.post("/api/auth/register")
async def register(request):
    b = await body(request)
    username, password = b.get("username"), b.get("password")
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}", username):
        fail(400, "invalid username")
    if not isinstance(password, str) or len(password) < 8:
        fail(400, "invalid password")
    display = b.get("display_name", username)
    if not isinstance(display, str): fail(400, "invalid display_name")
    salt = secrets.token_bytes(16)
    with tx() as c:
        try:
            c.execute("INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)",
                      (username,display, salt, make_hash(password,salt)))
        except Exception as e:
            if "UNIQUE" in str(e): fail(409, "username already exists")
            raise
        uid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        token = secrets.token_urlsafe(32)
        c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)", (token,uid))
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return web.json_response({"user":user_obj(u),"token":token}, status=201)

@routes.post("/api/auth/login")
async def login(request):
    b = await body(request)
    if not isinstance(b.get("username"),str) or not isinstance(b.get("password"),str):
        fail(400, "invalid credentials")
    c=getdb(); u=c.execute("SELECT * FROM users WHERE username=?", (b["username"],)).fetchone()
    if not u or not hmac.compare_digest(make_hash(b["password"],u["password_salt"]),u["password_hash"]):
        fail(401, "invalid credentials")
    token=secrets.token_urlsafe(32)
    with tx() as c: c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(token,u["id"]))
    return web.json_response({"user":user_obj(u),"token":token})

@routes.get("/api/auth/me")
async def me(request):
    return web.json_response({"user":user_obj(request["user"])})

@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    from core import user_by_id
    u=user_by_id(getdb(),int(request.match_info["id"]))
    if not u: fail(404,"user not found")
    return web.json_response({"user":user_obj(u)})

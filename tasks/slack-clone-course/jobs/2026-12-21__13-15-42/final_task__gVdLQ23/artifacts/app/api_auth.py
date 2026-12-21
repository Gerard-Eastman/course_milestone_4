import hashlib
import re
import secrets
from aiohttp import web
from core import db, tx, fail, parse_body, now, user_obj

routes = web.RouteTableDef()

def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120000)

@routes.post("/api/auth/register")
async def register(request):
    b = await parse_body(request)
    username = b.get("username")
    password = b.get("password")
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}", username):
        fail(400, "invalid username")
    if not isinstance(password, str) or len(password) < 8:
        fail(400, "invalid password")
    display = b.get("display_name", username)
    if not isinstance(display, str):
        fail(400, "invalid display_name")
    salt = secrets.token_bytes(16)
    ph = _hash(password, salt)
    token = secrets.token_urlsafe(32)
    c = db()
    try:
        with tx(c):
            cur = c.execute("INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)",
                            (username, display, salt, ph))
            uid = cur.lastrowid
            c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)", (token, uid))
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    finally:
        c.close()
    return web.json_response({"user": user_obj(u), "token": token}, status=201)

@routes.post("/api/auth/login")
async def login(request):
    b = await parse_body(request)
    username = b.get("username")
    password = b.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        fail(400, "invalid credentials")
    c = db()
    u = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not u or not secrets.compare_digest(_hash(password, u["password_salt"]), u["password_hash"]):
        c.close()
        fail(401, "invalid credentials")
    token = secrets.token_urlsafe(32)
    with tx(c):
        c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)", (token, u["id"]))
    c.close()
    return web.json_response({"user": user_obj(u), "token": token})

@routes.get("/api/auth/me")
async def me(request):
    return web.json_response({"user": user_obj(request["user"])})


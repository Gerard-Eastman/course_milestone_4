import re
from aiohttp import web
import core

routes = web.RouteTableDef()

@routes.post("/api/auth/register")
async def register(request):
    body = await core.parse_body(request)
    username = body.get("username")
    password = body.get("password")
    display = body.get("display_name", username)
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,64}", username):
        core.fail(400, "invalid username")
    if not isinstance(password, str) or len(password) < 8:
        core.fail(400, "invalid password")
    if not isinstance(display, str):
        core.fail(400, "invalid display_name")
    salt = core.secrets.token_bytes(16)
    token = core.new_token()
    with core.tx() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            core.fail(409, "username already exists")
        cur = c.execute("""INSERT INTO users(username,display_name,password_salt,password_hash,created_at)
                           VALUES(?,?,?,?,?)""",
                        (username, display, salt, core.password_hash(password, salt), core.now()))
        uid = cur.lastrowid
        c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)", (token, uid))
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return web.json_response({"user": core.user_obj(row), "token": token}, status=201)

@routes.post("/api/auth/login")
async def login(request):
    body = await core.parse_body(request)
    username = body.get("username")
    password = body.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        core.fail(400, "invalid credentials")
    row = core.db().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not row or not core.secrets.compare_digest(core.password_hash(password, row["password_salt"]), row["password_hash"]):
        core.fail(401, "invalid credentials")
    token = core.new_token()
    with core.tx() as c:
        c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)", (token, row["id"]))
    return web.json_response({"user": core.user_obj(row), "token": token})

@routes.get("/api/auth/me")
async def me(request):
    return web.json_response({"user": core.user_obj(request["user"])})

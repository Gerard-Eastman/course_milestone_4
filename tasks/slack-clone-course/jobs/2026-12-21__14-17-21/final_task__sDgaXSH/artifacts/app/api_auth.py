from aiohttp import web
import os, secrets
from core import db, tx, fail, parse_body, user_obj, new_token, password_hash, valid_username
routes = web.RouteTableDef()
@routes.post("/api/auth/register")
async def register(request):
    b=await parse_body(request)
    u=b.get("username"); p=b.get("password")
    if not valid_username(u) or not isinstance(p,str) or len(p)<8: fail(400,"invalid registration")
    display=b.get("display_name",u)
    if not isinstance(display,str): fail(400,"invalid display_name")
    salt=secrets.token_bytes(16); ph=password_hash(p,salt); tok=new_token()
    c=db()
    try:
        with tx(c):
            cur=c.execute("INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)",(u,display,salt,ph))
            uid=cur.lastrowid
            c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(tok,uid))
        r=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
        return web.json_response({"user":user_obj(r),"token":tok},status=201)
    finally: c.close()
@routes.post("/api/auth/login")
async def login(request):
    b=await parse_body(request)
    u=b.get("username"); p=b.get("password")
    if not isinstance(u,str) or not isinstance(p,str): fail(400,"invalid login")
    c=db()
    try:
        r=c.execute("SELECT * FROM users WHERE username=?",(u,)).fetchone()
        if not r or not secrets.compare_digest(password_hash(p,r["password_salt"]),r["password_hash"]): fail(401,"invalid credentials")
        tok=new_token()
        with tx(c): c.execute("INSERT INTO tokens(token,user_id) VALUES(?,?)",(tok,r["id"],))
        return web.json_response({"user":user_obj(r),"token":tok})
    finally: c.close()
@routes.get("/api/auth/me")
async def me(request):
    return web.json_response({"user":user_obj(request["user"])})

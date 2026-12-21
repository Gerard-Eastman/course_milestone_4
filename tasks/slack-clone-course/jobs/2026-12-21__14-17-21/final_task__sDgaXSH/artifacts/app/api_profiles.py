from aiohttp import web
from core import db, tx, fail, parse_body, user_obj, user_by_id
routes=web.RouteTableDef()
def uid(req): return int(req["user"]["id"])
@routes.get("/api/users/{id:[0-9]+}")
async def get_user(request):
    c=db()
    try:
        u=user_by_id(c,int(request.match_info["id"]))
        if not u: fail(404,"user not found")
        return web.json_response({"user":user_obj(u)})
    finally: c.close()
@routes.patch("/api/users/me")
async def patch_me(request):
    b=await parse_body(request); allowed={"display_name","timezone","avatar_url","status_text","status_emoji"}
    c=db()
    try:
        fields=[]; vals=[]
        for k,v in b.items():
            if k not in allowed: continue
            if not isinstance(v,str) or len(v)>250: fail(400,"invalid profile")
            if k=="timezone":
                valid = v in ("UTC","GMT") or v.startswith(("Etc/","America/","Europe/","Asia/","Australia/","Africa/","Pacific/"))
                if not valid or len(v)>64: fail(400,"invalid timezone")
            fields.append(k+"=?"); vals.append(v)
        if fields:
            with tx(c): c.execute("UPDATE users SET "+",".join(fields)+" WHERE id=?",(*vals,uid(request)))
        return web.json_response({"user":user_obj(user_by_id(c,uid(request)))})
    finally: c.close()

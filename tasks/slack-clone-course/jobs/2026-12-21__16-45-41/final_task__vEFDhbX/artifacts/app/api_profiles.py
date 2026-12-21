from aiohttp import web
import core
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
routes=web.RouteTableDef()
@routes.patch("/api/users/me")
async def patch_me(req):
    b=await core.parse_body(req); c=core.db(); uid=req["user"]["id"]
    vals={}
    for k in ("display_name","timezone","avatar_url","status_text","status_emoji"):
        if k in b:
            if not isinstance(b[k],str): c.close(); core.fail(400,"invalid profile")
            if k=="display_name" and (not b[k].strip() or len(b[k])>80): c.close(); core.fail(400,"invalid display_name")
            if k=="status_text" and len(b[k])>100: c.close(); core.fail(400,"invalid status_text")
            if k=="status_emoji" and len(b[k])>64: c.close(); core.fail(400,"invalid status_emoji")
            if k=="avatar_url" and len(b[k])>500: c.close(); core.fail(400,"invalid avatar_url")
            vals[k]=b[k]
    if "timezone" in vals and (not vals["timezone"] or len(vals["timezone"])>64):
        c.close(); core.fail(400,"invalid timezone")
    if "timezone" in vals:
        try: ZoneInfo(vals["timezone"])
        except ZoneInfoNotFoundError:
            c.close(); core.fail(400,"invalid timezone")
    with core.tx(c):
        for k,v in vals.items(): c.execute("UPDATE users SET "+k+"=? WHERE id=?",(v,uid))
        r=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
        core.emit_global(c,{"type":"user.updated","user":core.user_obj(r)})
    c.close()
    return web.json_response({"user":core.user_obj(r)})

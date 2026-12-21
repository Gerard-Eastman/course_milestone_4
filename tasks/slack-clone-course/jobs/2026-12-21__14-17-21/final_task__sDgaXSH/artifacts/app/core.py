import sqlite3, json, hashlib, secrets, base64, datetime, re, os
DB_PATH = "/app/data/huddle.db"
def db():
    os.makedirs("/app/data", exist_ok=True)
    c = sqlite3.connect(DB_PATH, isolation_level=None, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c
def tx(c):
    class T:
        def __enter__(self):
            c.execute("BEGIN IMMEDIATE"); return c
        def __exit__(self, typ, val, tb):
            c.execute("ROLLBACK" if typ else "COMMIT")
    return T()
class Failure(Exception):
    def __init__(self, status, msg):
        self.status, self.msg = status, msg
def fail(status, msg):
    raise Failure(status, msg)
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
async def parse_body(request):
    raw = await request.read()
    if not raw: return {}
    try: x = json.loads(raw)
    except Exception: fail(400, "invalid JSON")
    if not isinstance(x, dict): fail(400, "body must be an object")
    return x
def is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)
def as_id(x):
    if is_int(x): return x
    if isinstance(x,str) and x.isdigit(): return int(x)
    return None
def user_obj(r):
    return {"id":int(r["id"]),"username":r["username"],"display_name":r["display_name"],
            "timezone":r["timezone"],"avatar_url":r["avatar_url"],"status_text":r["status_text"],
            "status_emoji":r["status_emoji"]}
def user_by_id(c, uid):
    return c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
def token_user(c, token):
    if not token: return None
    r=c.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?", (token,)).fetchone()
    return r
def new_token():
    return secrets.token_urlsafe(32)
def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120000)
def valid_username(x):
    return isinstance(x,str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}",x) is not None
def ws_obj(r):
    return {"id":int(r["id"]),"slug":r["slug"],"name":r["name"],"owner_id":int(r["owner_id"]),"join_mode":r["join_mode"]}
def channel_obj(r):
    return {"id":int(r["id"]),"workspace_id":int(r["workspace_id"]),"name":r["name"],"is_private":bool(r["is_private"]),"is_dm":bool(r["is_dm"]),"topic":r["topic"],"is_archived":bool(r["is_archived"])}
def get_ws(c,slug):
    r=c.execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not r: fail(404,"workspace not found")
    return r
def get_channel(c,cid):
    r=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: fail(404,"channel not found")
    return r
def role_of(c,wid,uid):
    r=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone()
    return r["role"] if r else None
def is_ch_member(c,cid,uid):
    return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone() is not None
def member_obj(c,wid,uid,role=None):
    u=user_by_id(c,uid)
    if role is None:
        x=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(wid,uid)).fetchone(); role=x["role"]
    return {"user_id":int(uid),"role":role,"username":u["username"],"display_name":u["display_name"],"user":user_obj(u)}

def not_archived(ch):
    if ch["is_archived"]:
        fail(423, "channel archived")
    return ch
def invitation_obj(r):
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":r["expires_at"],"invited_user_id":(int(r["invited_user_id"]) if r["invited_user_id"] is not None else None),"created_by":int(r["created_by"]),"created_at":r["created_at"]}

def emit_event(c, channel_id, kind, payload):
    row=c.execute("SELECT COALESCE(MAX(event_id),0)+1 AS n FROM events WHERE channel_id=?",(channel_id,)).fetchone()
    eid=int(row["n"])
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(channel_id,eid,kind,json.dumps(payload)))
    return eid

def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}
def files_of(c, mid):
    return [file_obj(x) for x in c.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(mid,)).fetchall()]

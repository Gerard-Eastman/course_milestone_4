import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
from contextlib import contextmanager
from aiohttp import web

DB_PATH = "/app/data/huddle.db"
_conn = None

def db():
    global _conn
    if _conn is None:
        os.makedirs("/app/data", exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA busy_timeout=10000")
    return _conn

@contextmanager
def tx():
    c = db()
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise

class AppError(Exception):
    def __init__(self, status, msg):
        self.status = status
        self.msg = msg
        super().__init__(msg)

def fail(status, msg):
    raise AppError(status, msg)

def parse_body(request):
    async def inner():
        raw = await request.read()
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except Exception:
            fail(400, "invalid JSON")
        if not isinstance(value, dict):
            fail(400, "body must be an object")
        return value
    return inner()

def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)

def as_id(v):
    if is_int(v) and v > 0:
        return v
    if isinstance(v, str) and v.isdigit() and int(v) > 0:
        return int(v)
    return None

def require_id(v):
    x = as_id(v)
    if x is None:
        fail(400, "invalid id")
    return x

def head(channel_id):
    row = db().execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (channel_id,)).fetchone()
    return int(row["n"])

def user_obj(row):
    if not row:
        return None
    return {k: (row[k] if row[k] is not None else "") for k in
            ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}

def ws_obj(row):
    return {"id": row["id"], "slug": row["slug"], "name": row["name"], "owner_id": row["owner_id"], "join_mode": row["join_mode"]}

def channel_obj(row):
    return {"id": row["id"], "workspace_id": row["workspace_id"], "name": row["name"],
            "is_private": bool(row["is_private"]), "is_dm": bool(row["is_dm"]),
            "topic": row["topic"] or "", "is_archived": bool(row["is_archived"])}

def file_obj(row):
    return {"id": int(row["id"]), "uploader_id": int(row["uploader_id"]), "filename": row["filename"],
            "content_type": row["content_type"], "size": int(row["size"]), "created_at": row["created_at"]}

def files_of(message_id, conn=None):
    try:
        q = conn or db()
        return [file_obj(x) for x in q.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos", (message_id,)).fetchall()]
    except sqlite3.OperationalError:
        return []

def message_obj(row, conn=None):
    if not row:
        return None
    c = conn or db()
    u = c.execute("SELECT * FROM users WHERE id=?", (row["author_id"],)).fetchone()
    reacts = []
    for r in c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid", (row["id"],)):
        item = next((x for x in reacts if x["emoji"] == r["emoji"]), None)
        if item is None:
            item = {"emoji": r["emoji"], "count": 0, "user_ids": []}
            reacts.append(item)
        item["user_ids"].append(int(r["user_id"]))
        item["count"] = len(item["user_ids"])
    mentions = [int(x[0]) for x in c.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid", (row["id"],))]
    files = files_of(row["id"], c)
    return {"id": row["id"], "channel_id": row["channel_id"], "author_id": row["author_id"],
            "author": user_obj(u), "body": row["body"], "parent_id": row["parent_id"],
            "reply_count": c.execute("SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0", (row["id"],)).fetchone()[0],
            "created_at": row["created_at"], "edited_at": row["edited_at"], "files": files,
            "reactions": reacts, "mentions": mentions}

def role_of(user_id, workspace_id):
    r = db().execute("SELECT role FROM members WHERE user_id=? AND workspace_id=?", (user_id, workspace_id)).fetchone()
    return r["role"] if r else None

def can_access(user_id, channel_id):
    r = db().execute("""SELECT c.*,m.role FROM channels c LEFT JOIN members m ON m.workspace_id=c.workspace_id AND m.user_id=?
                        WHERE c.id=?""", (user_id, channel_id)).fetchone()
    if not r:
        return False
    if r["is_dm"]:
        return db().execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id,user_id)).fetchone() is not None
    return db().execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id,user_id)).fetchone() is not None or (not r["is_private"] and r["role"] is not None)

def emit(c, channel_id, kind, fields):
    event_id = int(c.execute("SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?", (channel_id,)).fetchone()[0])
    payload = {"type": kind, "event_id": event_id, "channel_id": channel_id}
    payload.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)", (channel_id,event_id,kind,json.dumps(payload,separators=(",",":"))))
    return event_id, payload

def enc_cursor(name, last_id):
    raw = json.dumps({"list":name,"id":int(last_id)}, separators=(",",":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")

def dec_cursor(value, name):
    if not value:
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "="*((4-len(value)%4)%4))
        obj = json.loads(raw)
        if obj.get("list") != name or not is_int(obj.get("id")):
            raise ValueError()
        return obj["id"]
    except Exception:
        fail(400, "invalid cursor")

def read_state(user_id, channel_id):
    r=db().execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(user_id,channel_id)).fetchone()
    last=int(r["last_read_event_id"]) if r else 0
    head_id=head(channel_id)
    if last>head_id: last=0
    unread=db().execute("SELECT COUNT(*) FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?",(channel_id,last)).fetchone()[0]
    mentions=db().execute("SELECT COUNT(DISTINCT m.id) FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND x.user_id=?",(channel_id,last,user_id)).fetchone()[0]
    return {"channel_id":channel_id,"last_read_event_id":last,"unread_count":int(unread),"mention_count":int(mentions)}

def resolve_mentions(c, message_id, body, author_id, workspace_id):
    import re
    tokens = re.findall(r"(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])", body)
    row = c.execute("SELECT channel_id FROM messages WHERE id=?", (message_id,)).fetchone()
    if not row:
        return
    channel_id = row[0]
    seen = set()
    for name in tokens:
        if name == "channel":
            ids = [x[0] for x in c.execute(
                "SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",
                (channel_id,)).fetchall()]
        else:
            user = c.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()
            ids = [user[0]] if user else []
        for uid in ids:
            if uid == author_id or uid in seen:
                continue
            if c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",
                         (workspace_id, uid)).fetchone():
                c.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",
                          (message_id, uid))
                seen.add(uid)

def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120000)

def new_token():
    return secrets.token_urlsafe(32)

def user_by_id(user_id):
    return db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()

def get_ws(slug):
    r = db().execute("SELECT * FROM workspaces WHERE slug=?", (slug,)).fetchone()
    if not r:
        fail(404, "workspace not found")
    return r

def get_channel(channel_id):
    r = db().execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not r:
        fail(404, "channel not found")
    return r

def is_ch_member(user_id, channel_id):
    return db().execute("SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?", (user_id,channel_id)).fetchone() is not None

def not_archived(channel):
    if channel["is_archived"]:
        fail(423, "channel is archived")
    return channel

def member_obj(row):
    u = db().execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
    obj = user_obj(u)
    return {"user_id": int(row["user_id"]), "role": row["role"], "username": obj["username"], "display_name": obj["display_name"], "user": obj}

def invitation_obj(row):
    exp = row["expires_at"]
    expires = None
    if exp is not None:
        try:
            from datetime import datetime, timezone
            expires = datetime.fromtimestamp(float(exp), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
        except Exception:
            expires = exp
    return {"code":row["code"],"workspace_id":int(row["workspace_id"]),"max_uses":int(row["max_uses"]),
            "uses":int(row["uses"]),"expires_at":expires,"invited_user_id":row["invited_user_id"],
            "created_by":int(row["created_by"]),"created_at":row["created_at"]}

def can_access(user_id, channel_id):
    r=db().execute("SELECT c.*,m.role FROM channels c LEFT JOIN members m ON m.workspace_id=c.workspace_id AND m.user_id=? WHERE c.id=?",(user_id,channel_id)).fetchone()
    if not r: return False
    if r["is_dm"]: return is_ch_member(user_id,channel_id)
    return is_ch_member(user_id,channel_id) or (not r["is_private"] and r["role"] in ("owner","admin","member"))

def need_access(user_id, channel_id):
    get_channel(channel_id)
    if not can_access(user_id,channel_id): fail(403,"forbidden")

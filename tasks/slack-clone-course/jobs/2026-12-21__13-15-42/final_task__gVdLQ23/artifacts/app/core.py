import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from aiohttp import web

DB_PATH = "/app/data/huddle.db"

def db():
    os.makedirs("/app/data", exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    c.execute("CREATE TABLE IF NOT EXISTS presence (conn_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, node_id INTEGER NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id INTEGER NOT NULL, handle TEXT NOT NULL, name TEXT NOT NULL, created_by INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(workspace_id,handle))")
    c.execute("CREATE TABLE IF NOT EXISTS group_members (group_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(group_id,user_id))")
    return c

def tx(c):
    class Ctx:
        def __enter__(self):
            c.execute("BEGIN IMMEDIATE")
            return c
        def __exit__(self, typ, val, tb):
            c.execute("ROLLBACK" if typ else "COMMIT")
    return Ctx()

class HuddleError(Exception):
    def __init__(self, status, msg):
        self.status = status
        self.msg = msg
        super().__init__(msg)

def fail(status, msg):
    raise HuddleError(status, msg)

def parse_body(request):
    async def inner():
        if not request.body_exists:
            return {}
        raw = await request.read()
        if not raw:
            return {}
        try:
            obj = json.loads(raw)
        except Exception:
            fail(400, "invalid JSON")
        if not isinstance(obj, dict):
            fail(400, "body must be an object")
        return obj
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

def head(c, channel_id):
    r = c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (channel_id,)).fetchone()
    return int(r["n"])

def user_obj(r):
    return {"id": int(r["id"]), "username": r["username"], "display_name": r["display_name"],
            "timezone": r["timezone"], "avatar_url": r["avatar_url"], "status_text": r["status_text"],
            "status_emoji": r["status_emoji"]}

def user_by_id(c, user_id):
    return c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()

def ws_obj(r):
    return {"id": int(r["id"]), "slug": r["slug"], "name": r["name"], "owner_id": int(r["owner_id"]),
            "join_mode": r["join_mode"]}

def channel_obj(r):
    return {"id": int(r["id"]), "workspace_id": int(r["workspace_id"]), "name": r["name"],
            "is_private": bool(r["is_private"]), "is_dm": bool(r["is_dm"]),
            "topic": r["topic"] or "", "is_archived": bool(r["is_archived"]),
            "created_by": int(r["created_by"])}

def file_obj(r):
    return {"id": int(r["id"]), "uploader_id": int(r["uploader_id"]), "filename": r["filename"],
            "content_type": r["content_type"], "size": int(r["size"]), "created_at": r["created_at"]}

def files_of(c, message_id):
    return [file_obj(r) for r in c.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos", (message_id,)).fetchall()]

def message_obj(c, r):
    u = c.execute("SELECT * FROM users WHERE id=?", (r["author_id"],)).fetchone()
    reactions = []
    for x in c.execute("SELECT emoji, user_id FROM reactions WHERE message_id=? ORDER BY rowid", (r["id"],)):
        q = next((z for z in reactions if z["emoji"] == x["emoji"]), None)
        if not q:
            q = {"emoji": x["emoji"], "count": 0, "user_ids": []}
            reactions.append(q)
        q["count"] += 1
        q["user_ids"].append(int(x["user_id"]))
    files = files_of(c, r["id"]) if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='files'").fetchone() else []
    return {"id": int(r["id"]), "channel_id": int(r["channel_id"]), "author_id": int(r["author_id"]),
            "author": user_obj(u), "body": r["body"], "parent_id": r["parent_id"],
            "reply_count": int(c.execute("SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0", (r["id"],)).fetchone()[0]),
            "created_at": r["created_at"], "edited_at": r["edited_at"], "files": files,
            "reactions": reactions, "mentions": [int(x[0]) for x in c.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid", (r["id"],))]}

def role_of(c, workspace_id, user_id):
    r = c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?", (workspace_id, user_id)).fetchone()
    return r["role"] if r else None

def get_channel(c, channel_id):
    r = c.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not r:
        fail(404, "channel not found")
    return r

def need_access(c, channel_id, user_id):
    if not can_access(c, channel_id, user_id):
        fail(403, "forbidden")
    return get_channel(c, channel_id)

def not_archived(r):
    if r["is_archived"]:
        fail(423, "channel is archived")
    return r

def is_ch_member(c, channel_id, user_id):
    return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id, user_id)).fetchone() is not None

def can_access(c, channel_id, user_id):
    r = c.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not r:
        return False
    if r["is_dm"]:
        return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id, user_id)).fetchone() is not None
    role = role_of(c, r["workspace_id"], user_id)
    if not role:
        return False
    if c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id, user_id)).fetchone() is not None:
        return True
    if not r["is_private"] and role in ("owner", "admin", "member"):
        return True
    return False

def emit(c, channel_id, kind, fields):
    eid = head(c, channel_id) + 1
    payload = {"type": kind, "event_id": eid, "channel_id": int(channel_id)}
    payload.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",
              (channel_id, eid, kind, json.dumps(payload, separators=(",", ":"))))
    return eid, payload

def enc_cursor(name, last_id):
    return base64.urlsafe_b64encode(json.dumps({"list": name, "id": int(last_id)}).encode()).decode().rstrip("=")

def dec_cursor(cur, name):
    if not cur:
        return None
    try:
        raw = base64.urlsafe_b64decode(cur + "=" * (-len(cur) % 4))
        x = json.loads(raw)
        if x.get("list") != name or not is_int(x.get("id")):
            raise ValueError()
        return x["id"]
    except Exception:
        fail(400, "invalid cursor")

def read_state(c, user_id, channel_id):
    r = c.execute("SELECT * FROM read_state WHERE user_id=? AND channel_id=?", (user_id, channel_id)).fetchone()
    last = int(r["last_read_event_id"]) if r else 0
    unread = c.execute("SELECT COUNT(*) FROM messages WHERE channel_id=? AND COALESCE(event_id,0)>? AND deleted=0", (channel_id, last)).fetchone()[0]
    mentions = c.execute("SELECT COUNT(*) FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.event_id>? AND m.deleted=0 AND x.user_id=?", (channel_id, last, user_id)).fetchone()[0]
    return {"channel_id": int(channel_id), "last_read_event_id": last, "unread_count": int(unread), "mention_count": int(mentions)}

def resolve_mentions(c, body, channel_id, author_id):
    ch = c.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not ch:
        return []
    members=[int(x[0]) for x in c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(channel_id,))]
    out=[]
    import re
    for token in re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])", body):
        ids=[]; restricted=True
        g=c.execute("SELECT id FROM groups WHERE workspace_id=? AND handle=?",(ch["workspace_id"],token)).fetchone() if ch["workspace_id"] else None
        if g:
            ids=[int(x[0]) for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],))]
        elif token.split("-",1)[0]=="channel":
            ids=members
        elif token.split("-",1)[0]=="here":
            ids=[int(x[0]) for x in c.execute("SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid",(channel_id,))]
        else:
            restricted=False
            name=token.split("-",1)[0]
            u=c.execute("SELECT id FROM users WHERE username=? AND id IN (SELECT user_id FROM members WHERE workspace_id=?)",(name,ch["workspace_id"])).fetchone()
            if u: ids=[int(u["id"])]
        for x in ids:
            if x!=author_id and (not restricted or x in members) and x not in out:
                out.append(x)
    return out

import os, sqlite3, json, base64, hashlib, hmac, re
from datetime import datetime, timezone

DB_PATH = "/app/data/huddle.db"

def db():
    c = sqlite3.connect(DB_PATH, isolation_level=None, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c

_conn = None
def getdb():
    global _conn
    if _conn is None:
        _conn = db()
    return _conn

class Failure(Exception):
    def __init__(self, status, msg):
        self.status, self.msg = status, msg
        super().__init__(msg)

def fail(status, msg):
    raise Failure(status, msg)

class Tx:
    def __enter__(self):
        self.c = getdb()
        self.c.execute("BEGIN IMMEDIATE")
        return self.c
    def __exit__(self, typ, value, tb):
        if typ:
            self.c.execute("ROLLBACK")
        else:
            self.c.execute("COMMIT")
        return False

def tx():
    return Tx()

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

def parse_body(request):
    raw = request._read_bytes if hasattr(request, "_read_bytes") else None
    try:
        data = json.loads(raw.decode() if raw else "{}")
    except Exception:
        fail(400, "invalid JSON")
    if not isinstance(data, dict):
        fail(400, "body must be an object")
    return data

def user_obj(r):
    if not r:
        return None
    return {k: (r[k] if r[k] is not None else "") for k in
            ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}

def ws_obj(r):
    return {"id": int(r["id"]), "slug": r["slug"], "name": r["name"], "owner_id": int(r["owner_id"]),
            "join_mode": r["join_mode"]}

def channel_obj(r):
    return {"id": int(r["id"]), "workspace_id": int(r["workspace_id"]), "name": r["name"],
            "is_private": bool(r["is_private"]), "is_dm": bool(r["is_dm"]),
            "topic": r["topic"] or "", "is_archived": bool(r["is_archived"])}

def role_of(c, workspace_id, user_id):
    r = c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?", (workspace_id,user_id)).fetchone()
    return r["role"] if r else None

def can_access(c, channel_id, user_id, write=False):
    ch = c.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not ch:
        return None
    direct = c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id,user_id)).fetchone()
    if direct:
        return ch
    if ch["is_dm"]:
        return None
    role = role_of(c, ch["workspace_id"], user_id)
    if role and not ch["is_private"]:
        return ch
    return None

def head(c, channel_id):
    r = c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (channel_id,)).fetchone()
    return int(r["n"])

def emit(c, channel_id, kind, fields=None):
    eid = head(c, channel_id) + 1
    payload = {"type": kind, "event_id": eid, "channel_id": int(channel_id)}
    if fields:
        payload.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",
              (channel_id,eid,kind,json.dumps(payload,separators=(",",":"))))
    return eid, payload

def enc_cursor(name, last_id):
    raw = json.dumps({"list":name,"last":int(last_id)}, separators=(",",":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")

def dec_cursor(value, name):
    if not value:
        return None
    try:
        raw = value + "=" * (-len(value) % 4)
        obj = json.loads(base64.urlsafe_b64decode(raw).decode())
        if obj.get("list") != name or not is_int(obj.get("last")):
            fail(400, "invalid cursor")
        return obj["last"]
    except Failure:
        raise
    except Exception:
        fail(400, "invalid cursor")

def read_state(c, user_id, channel_id):
    r = c.execute("SELECT * FROM read_state WHERE user_id=? AND channel_id=?", (user_id,channel_id)).fetchone()
    last = int(r["last_read_event_id"]) if r else 0
    unread = c.execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND event_id>? AND deleted=0", (channel_id,last)).fetchone()["n"]
    mentions = c.execute("""SELECT COUNT(*) n FROM mentions m JOIN messages x ON x.id=m.message_id
                            WHERE m.user_id=? AND x.channel_id=? AND x.event_id>? AND x.deleted=0""",
                         (user_id,channel_id,last)).fetchone()["n"]
    return {"channel_id": int(channel_id), "last_read_event_id": last,
            "unread_count": int(unread), "mention_count": int(mentions)}

def message_obj(c, r):
    if not r:
        return None
    author = c.execute("SELECT * FROM users WHERE id=?", (r["author_id"],)).fetchone()
    reacts = []
    grouped = {}
    for x in c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid", (r["id"],)):
        if x["emoji"] not in grouped:
            grouped[x["emoji"]] = []
        grouped[x["emoji"]].append(int(x["user_id"]))
    for emoji, ids in grouped.items():
        reacts.append({"emoji":emoji,"count":len(ids),"user_ids":ids})
    replies = c.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0", (r["id"],)).fetchone()["n"]
    mids = [int(x["user_id"]) for x in c.execute("SELECT user_id FROM mentions WHERE message_id=? AND user_id<>? ORDER BY rowid", (r["id"],int(r["author_id"])))]
    return {"id":int(r["id"]), "channel_id":int(r["channel_id"]), "author_id":int(r["author_id"]),
            "author":user_obj(author), "body":"" if r["deleted"] else r["body"], "parent_id":r["parent_id"],
            "reply_count":int(replies), "created_at":r["created_at"], "edited_at":r["edited_at"],
            "files":files_of(c,r["id"]), "reactions":reacts, "mentions":mids}

def resolve_mentions(c, body, channel_id, author_id):
    import re
    ch=c.execute("SELECT workspace_id FROM channels WHERE id=?",(channel_id,)).fetchone()
    out=[]; seen=set()
    for token in re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body or ""):
        base=token.split("-",1)[0]; ids=[]
        g=c.execute("SELECT id FROM groups WHERE workspace_id=? AND handle=?",(ch["workspace_id"],token)).fetchone()
        if g: ids=[x["user_id"] for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],))]
        elif base=="channel":
            ids=[x["user_id"] for x in c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(channel_id,))]
        elif base=="here":
            ids=[x["user_id"] for x in c.execute("SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid",(channel_id,))]
        else:
            u=c.execute("SELECT id FROM users WHERE username=?",(base,)).fetchone()
            if u and c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(ch["workspace_id"],u["id"])).fetchone(): ids=[u["id"]]
        for i in ids:
            i=int(i)
            if i!=int(author_id) and i not in seen:
                seen.add(i);out.append(i)
    return [i for i in out if int(i) != int(author_id)]

def user_by_id(c, uid):
    return c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

def get_ws(c, slug):
    r=c.execute("SELECT * FROM workspaces WHERE slug=?", (slug,)).fetchone()
    if not r: fail(404,"workspace not found")
    return r

def get_channel(c, cid):
    r=c.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
    if not r: fail(404,"channel not found")
    return r

def is_ch_member(c, cid, uid):
    return bool(c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone())

def member_obj(c, workspace_id, uid):
    r=c.execute("SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?",(workspace_id,uid)).fetchone()
    if not r: return None
    return {"user_id":int(r["user_id"]),"role":r["role"],"username":r["username"],"display_name":r["display_name"],"user":user_obj(r)}

def invitation_obj(r):
    exp=r["expires_at"]
    if exp is not None:
        try: exp=datetime.fromtimestamp(float(exp),timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
        except Exception: pass
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":exp,"invited_user_id":r["invited_user_id"],"created_by":int(r["created_by"]),"created_at":r["created_at"]}

def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}

def files_of(c, message_id):
    try: rows=c.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos,id",(message_id,))
    except Exception: rows=[]
    return [file_obj(x) for x in rows]

def can_access(c, channel_id, user_id, write=False):
    ch=c.execute("SELECT * FROM channels WHERE id=?",(channel_id,)).fetchone()
    if not ch: return False
    if is_ch_member(c,channel_id,user_id): return True
    if ch["is_private"] or ch["is_dm"]: return False
    return role_of(c,ch["workspace_id"],user_id) in ("owner","admin","member")

def need_access(c, channel_id, user_id):
    if not can_access(c,channel_id,user_id): fail(403,"forbidden")
    return get_channel(c,channel_id)

def not_archived(ch):
    if ch["is_archived"]: fail(423,"channel is archived")
    return ch

def emit_global(c, frame):
    eid=head(c,0)+1
    payload=dict(frame)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(0,eid,payload.get("type","global"),json.dumps(payload,separators=(",",":"))))
    return eid,payload

def can_reach(ch, user_id, c=None):
    c=c or getdb()
    if can_access(c,ch["id"],user_id):
        return True
    if ch["is_private"] or ch["is_dm"]:
        return False
    w=c.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    return bool(w and w["join_mode"]=="open" and not role_of(c,ch["workspace_id"],user_id))

def can_read_file(r, user_id, c=None):
    c=c or getdb()
    if int(r["uploader_id"])==int(user_id):
        return True
    if r["message_id"] is None:
        return False
    m=c.execute("SELECT * FROM messages WHERE id=?",(r["message_id"],)).fetchone()
    if not m or m["deleted"]:
        return False
    ch=c.execute("SELECT * FROM channels WHERE id=?",(m["channel_id"],)).fetchone()
    return bool(ch and can_access(c,ch["id"],user_id))

def scrub_events(c, message):
    rows=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=?",(message["channel_id"],message["event_id"])).fetchall()
    for row in rows:
        try:
            frame=json.loads(row["payload"])
            if frame.get("message",{}).get("id")==message["id"]:
                frame["message"]["body"]=""
                frame["message"]["files"]=[]
                c.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(frame,separators=(",",":")),row["seq"]))
        except Exception:
            pass

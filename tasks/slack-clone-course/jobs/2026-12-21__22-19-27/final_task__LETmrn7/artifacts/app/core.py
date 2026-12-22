import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
from contextlib import contextmanager

DB_PATH = "/app/data/huddle.db"
ON_COMMIT = []
_EMITTED = False

def db():
    os.makedirs("/app/data", exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c

@contextmanager
def tx(c=None):
    own = c is None
    c = c or db()
    global _EMITTED
    try:
        c.execute("BEGIN IMMEDIATE")
        _EMITTED=False
        yield c
        c.execute("COMMIT")
        if _EMITTED:
            for callback in list(ON_COMMIT):
                try: callback()
                except Exception: pass
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        if own:
            c.close()

class Failure(Exception):
    def __init__(self, status, msg):
        self.status = status
        self.msg = msg
        super().__init__(msg)

def fail(status, msg):
    raise Failure(status, msg)

def parse_body(request):
    async def inner():
        if not request.body_exists:
            return {}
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
    if is_int(v):
        return v
    if isinstance(v, str) and v.isdigit():
        return int(v)
    return None

def user_obj(r):
    return {"id": int(r["id"]), "username": r["username"], "display_name": r["display_name"], "timezone": r["timezone"], "avatar_url": r["avatar_url"], "status_text": r["status_text"], "status_emoji": r["status_emoji"]}

def user_by_id(c, uid):
    return c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

def ws_obj(r):
    return {"id": int(r["id"]), "slug": r["slug"], "name": r["name"], "owner_id": int(r["owner_id"]), "join_mode": r["join_mode"]}

def channel_obj(r):
    return {"id": int(r["id"]), "workspace_id": int(r["workspace_id"]), "name": r["name"], "topic": r["topic"] or "", "is_private": bool(r["is_private"]), "is_dm": bool(r["is_dm"]), "is_archived": bool(r["is_archived"])}

def role_of(c, workspace_id, user_id):
    r = c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?", (workspace_id,user_id)).fetchone()
    return r["role"] if r else None

def can_access(c, channel_id, user_id):
    ch=c.execute("SELECT * FROM channels WHERE id=?",(channel_id,)).fetchone()
    if not ch: return False
    if ch["is_dm"]:
        return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(channel_id,user_id)).fetchone() is not None
    if is_ch_member(c,channel_id,user_id): return True
    return (not ch["is_private"]) and role_of(c,ch["workspace_id"],user_id) in ("owner","admin","member")

def head(c, channel_id):
    r = c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (channel_id,)).fetchone()
    return int(r["n"])

def emit(c, channel_id, kind, fields=None):
    global _EMITTED
    _EMITTED=True
    event_id = head(c, channel_id) + 1
    frame = {"type": kind, "event_id": event_id, "channel_id": int(channel_id)}
    if fields:
        frame.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)", (channel_id,event_id,kind,json.dumps(frame,separators=(",",":"))))
    return frame

def enc_cursor(name, last_id):
    raw = json.dumps({"list":name,"id":int(last_id)},separators=(",",":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")

def dec_cursor(cur, name):
    if not cur:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cur + "=" * (-len(cur)%4))
        o = json.loads(raw)
        if o.get("list") != name or not is_int(o.get("id")):
            raise ValueError()
        return o["id"]
    except Exception:
        fail(400, "invalid cursor")

def read_state(c, user_id, channel_id):
    r = c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?", (user_id,channel_id)).fetchone()
    last = int(r["last_read_event_id"]) if r else 0
    head_id = head(c, channel_id)
    return {"channel_id": int(channel_id), "last_read_event_id": last, "unread_count": max(0, head_id-last), "mention_count": 0}

def resolve_mentions(c, body, channel_id, author_id):
    ch=c.execute("SELECT * FROM channels WHERE id=?",(channel_id,)).fetchone()
    if not ch: return []
    names=re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body or "")
    out=[]
    def add(x):
        x=int(x)
        if x!=author_id and x not in out: out.append(x)
    for token in names:
        g=c.execute("SELECT g.id FROM groups g WHERE g.workspace_id=? AND g.handle=?",(ch["workspace_id"],token)).fetchone()
        if g:
            for r in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],)):
                if c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(channel_id,r["user_id"])).fetchone(): add(r["user_id"])
            continue
        name=token.split("-",1)[0]
        if name=="channel":
            for r in c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(channel_id,)): add(r["user_id"])
        elif name=="here":
            for r in c.execute("SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid",(channel_id,)): add(r["user_id"])
        else:
            r=c.execute("SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE m.workspace_id=? AND u.username=?",(ch["workspace_id"],name)).fetchone()
            if r: add(r["id"])
    return out

def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}

def files_of(c, message_id):
    return [file_obj(r) for r in c.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos,id",(message_id,)).fetchall()]

def message_obj(c, r):
    author = user_by_id(c, r["author_id"])
    reactions = []
    for x in c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid", (r["id"],)):
        item=next((z for z in reactions if z["emoji"]==x["emoji"]),None)
        if item is None:
            item={"emoji":x["emoji"],"count":0,"user_ids":[]}
            reactions.append(item)
        item["count"]+=1
        item["user_ids"].append(int(x["user_id"]))
    mentions = [int(x["user_id"]) for x in c.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid", (r["id"],))]
    return {"id":int(r["id"]), "channel_id":int(r["channel_id"]), "author_id":int(r["author_id"]), "author":user_obj(author), "body":"" if r["deleted"] else r["body"], "parent_id":int(r["parent_id"]) if r["parent_id"] is not None else None, "reply_count":int(c.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(r["id"],)).fetchone()["n"]), "created_at":r["created_at"], "edited_at":r["edited_at"], "files":files_of(c,r["id"]) if not r["deleted"] else [], "reactions":reactions if not r["deleted"] else [], "mentions":mentions if not r["deleted"] else []}

def get_ws(c, slug):
    r=c.execute("SELECT * FROM workspaces WHERE slug=?", (slug,)).fetchone()
    if not r: fail(404,"workspace not found")
    return r

def get_channel(c, channel_id):
    r=c.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not r: fail(404,"channel not found")
    return r

def is_ch_member(c, channel_id, user_id):
    return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id,user_id)).fetchone() is not None

def not_archived(ch):
    if ch["is_archived"]:
        fail(423,"channel is archived")
    return ch

def member_obj(c, workspace_id, user_id):
    r=c.execute("SELECT m.*,u.username,u.display_name,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?", (workspace_id,user_id)).fetchone()
    if not r: return None
    u=user_by_id(c,user_id)
    return {"user_id":int(user_id),"role":r["role"],"username":r["username"],"display_name":r["display_name"],"user":user_obj(u)}

def invitation_obj(r):
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":r["expires_at"],"invited_user_id":int(r["invited_user_id"]) if r["invited_user_id"] is not None else None,"created_by":int(r["created_by"]),"created_at":r["created_at"]}

def need_access(c, channel_id, user_id):
    if not can_access(c, channel_id, user_id):
        fail(403,"forbidden")
    return get_channel(c,channel_id)

def read_state(c,user_id,channel_id):
    r=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(user_id,channel_id)).fetchone()
    last=int(r["last_read_event_id"]) if r else 0
    rows=c.execute("SELECT id,event_id FROM messages WHERE channel_id=? AND deleted=0 AND event_id>? ORDER BY id",(channel_id,last)).fetchall()
    unread=len(rows)
    mention=sum(1 for x in rows if c.execute("SELECT 1 FROM mentions WHERE message_id=? AND user_id=?",(x["id"],user_id)).fetchone())
    return {"channel_id":int(channel_id),"last_read_event_id":last,"unread_count":unread,"mention_count":mention}

def emit_global(c, frame):
    global _EMITTED
    _EMITTED=True
    eid=head(c,0)+1
    payload=dict(frame)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(0,eid,frame["type"],json.dumps(payload,separators=(",",":"))))
    return payload

def can_reach(c, ch, user_id):
    if can_access(c, int(ch["id"]), user_id):
        return True
    if ch["is_private"] or ch["is_dm"]:
        return False
    w=c.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    return bool(w and w["join_mode"]=="open" and role_of(c,ch["workspace_id"],user_id) is None)

def can_read_file(c, r, user_id):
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
    rows=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=?",(message["channel_id"],message["event_id"] or 0)).fetchall()
    for row in rows:
        try:
            frame=json.loads(row["payload"])
        except Exception:
            continue
        changed=False
        if isinstance(frame.get("message"),dict) and int(frame["message"].get("id",-1))==int(message["id"]):
            frame["message"]["body"]=""
            frame["message"]["files"]=[]
            changed=True
        if changed:
            c.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(frame,separators=(",",":")),row["seq"]))

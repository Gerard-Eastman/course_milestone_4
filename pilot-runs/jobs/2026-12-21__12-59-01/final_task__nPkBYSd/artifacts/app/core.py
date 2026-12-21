import sqlite3, json, base64, hashlib, os, re, secrets
from datetime import datetime, timezone
DB_PATH = "/app/data/huddle.db"
ON_COMMIT=[]
_EMITTED=False
def db():
    c = sqlite3.connect(DB_PATH, isolation_level=None, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c
_CONN = db()
def _migrate():
    _CONN.execute("CREATE TABLE IF NOT EXISTS presence (conn_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, node_id INTEGER NOT NULL)")
    fcols={r["name"] for r in _CONN.execute("PRAGMA table_info(files)").fetchall()}
    if "message_id" not in fcols: _CONN.execute("ALTER TABLE files ADD COLUMN message_id INTEGER")
    if "pos" not in fcols: _CONN.execute("ALTER TABLE files ADD COLUMN pos INTEGER")
    gcols={r["name"] for r in _CONN.execute("PRAGMA table_info(groups_tbl)").fetchall()}
    if "created_at" not in gcols: _CONN.execute("ALTER TABLE groups_tbl ADD COLUMN created_at TEXT")
    _CONN.commit()
_migrate()
def tx():
    class Ctx:
        def __enter__(self):
            global _EMITTED
            _EMITTED=False
            _CONN.execute("BEGIN IMMEDIATE")
            return _CONN
        def __exit__(self, typ, val, tb):
            global _EMITTED
            if typ: _CONN.rollback()
            else:
                _CONN.commit()
                if _EMITTED:
                    for fn in list(ON_COMMIT):
                        try: fn()
                        except Exception: pass
    return Ctx()
class Failure(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
def fail(status, msg):
    raise Failure(status, msg)
def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def parse_body(request):
    async def get():
        raw = await request.read()
        if not raw: return {}
        try: value = json.loads(raw)
        except Exception: fail(400, "invalid JSON")
        if not isinstance(value, dict): fail(400, "body must be an object")
        return value
    return get()
def is_int(v): return isinstance(v, int) and not isinstance(v, bool)
def as_id(v):
    if is_int(v): return v
    if isinstance(v, str) and re.fullmatch(r"[0-9]+", v): return int(v)
    return None
def user_obj(row):
    if not row: return None
    return {k: row[k] if row[k] is not None else "" for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
def user_by_id(uid):
    return _CONN.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
def ws_obj(row):
    return {"id":row["id"],"slug":row["slug"],"name":row["name"],"owner_id":row["owner_id"],"join_mode":row["join_mode"],"created_at":row["created_at"]}
def channel_obj(row):
    return {"id":row["id"],"workspace_id":row["workspace_id"],"name":row["name"],"is_private":bool(row["is_private"]),"is_dm":bool(row["is_dm"]),"topic":row["topic"] or "","is_archived":bool(row["is_archived"]),"created_by":row["created_by"],"created_at":row["created_at"]}
def role_of(uid, wid):
    r = _CONN.execute("SELECT role FROM members WHERE user_id=? AND workspace_id=?", (uid,wid)).fetchone()
    return r["role"] if r else None
def can_access(uid, cid):
    c = _CONN.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
    if not c: return False
    if c["is_dm"]:
        return bool(_CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (cid,uid)).fetchone())
    if _CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (cid,uid)).fetchone(): return True
    return bool(role_of(uid,c["workspace_id"]) in ("owner","admin","member") and not c["is_private"])
def head(cid):
    r = _CONN.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (cid,)).fetchone()
    return int(r["n"])
def enc_cursor(name, last):
    return base64.urlsafe_b64encode(json.dumps({"list":name,"last":last},separators=(",",":")).encode()).decode().rstrip("=")
def dec_cursor(cur, name):
    if not cur: return None
    try:
        s=cur+"="*((4-len(cur)%4)%4); x=json.loads(base64.urlsafe_b64decode(s))
        if x.get("list") != name or not is_int(x.get("last")) or x.get("last")<=0: fail(400,"invalid cursor")
        return x["last"]
    except Failure: raise
    except Exception: fail(400,"invalid cursor")
def read_state(uid,cid):
    r=_CONN.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone()
    last=int(r["last_read_event_id"]) if r else 0
    unread=_CONN.execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND COALESCE(event_id,0)>?",(cid,last)).fetchone()["n"]
    mentions=_CONN.execute("SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(m.event_id,0)>? AND x.user_id=?",(cid,last,uid)).fetchone()["n"]
    return {"channel_id":int(cid),"last_read_event_id":last,"unread_count":int(unread),"mention_count":int(mentions)}

def file_obj(row):
    return {"id":row["id"],"uploader_id":row["uploader_id"],"filename":row["filename"],"content_type":row["content_type"],"size":row["size"],"created_at":row["created_at"]}

def files_of(mid):
    return [file_obj(r) for r in _CONN.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(mid,)).fetchall()]

def message_obj(row):
    if not row: return None
    author=user_obj(_CONN.execute("SELECT * FROM users WHERE id=?",(row["author_id"],)).fetchone())
    reactions=[]
    for r in _CONN.execute("SELECT emoji, user_id FROM reactions WHERE message_id=? ORDER BY rowid",(row["id"],)):
        x=next((z for z in reactions if z["emoji"]==r["emoji"]),None)
        if not x: x={"emoji":r["emoji"],"count":0,"user_ids":[]}; reactions.append(x)
        x["count"]+=1; x["user_ids"].append(r["user_id"])
    mentions=[r["user_id"] for r in _CONN.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(row["id"],))]
    replies=_CONN.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(row["id"],)).fetchone()["n"]
    return {"id":row["id"],"channel_id":row["channel_id"],"author_id":row["author_id"],"author":author,"body":row["body"],"parent_id":row["parent_id"],"reply_count":replies,"created_at":row["created_at"],"edited_at":row["edited_at"],"files":files_of(row["id"]),"reactions":reactions,"mentions":mentions}
def resolve_mentions(body, cid, author):
    import re
    c=_CONN.execute("SELECT workspace_id FROM channels WHERE id=?",(cid,)).fetchone()
    if not c:return []
    out=[]
    tokens=re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body)
    members=[r["user_id"] for r in _CONN.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(cid,))]
    for token in tokens:
        ids=[]
        g=_CONN.execute("SELECT id FROM groups_tbl WHERE workspace_id=? AND handle=?",(c["workspace_id"],token)).fetchone()
        if g:
            ids=[r["user_id"] for r in _CONN.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],)) if r["user_id"] in members]
        else:
            name=token.split("-",1)[0]
            if name=="channel": ids=members
            elif name=="here":
                ids=[r["user_id"] for r in _CONN.execute("SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid",(cid,))]
            else:
                u=_CONN.execute("SELECT id FROM users WHERE username=?",(name,)).fetchone()
                if u and _CONN.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(c["workspace_id"],u["id"])).fetchone(): ids=[u["id"]]
        for x in ids:
            if x!=author and x not in out:out.append(x)
    return out

def emit(c, cid, kind, fields):
    eid=head(cid)+1
    payload={"type":kind,"event_id":eid,"channel_id":cid}; payload.update(fields)
    global _EMITTED
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(cid,eid,kind,json.dumps(payload)))
    _EMITTED=True
    return eid, payload
def get_ws(slug):
    r=_CONN.execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not r: fail(404,"workspace not found")
    return r
def get_channel(cid):
    r=_CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: fail(404,"channel not found")
    return r
def is_ch_member(uid,cid):
    return bool(_CONN.execute("SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone())
def member_obj(row):
    u=user_by_id(row["user_id"])
    return {"user_id":row["user_id"],"role":row["role"],"username":u["username"],"display_name":u["display_name"],"user":user_obj(u)}
def not_archived(row):
    if row["is_archived"]: fail(423,"channel archived")
    return row
def invitation_obj(row):
    return {"code":row["code"],"workspace_id":row["workspace_id"],"max_uses":row["max_uses"],"uses":row["uses"],"expires_at":row["expires_at"],"invited_user_id":row["invited_user_id"],"created_by":row["created_by"],"created_at":row["created_at"]}
def need_access(uid, cid):
    c=get_channel(cid)
    if not can_access(uid,cid): fail(403,"forbidden")
    return c

def emit_global(c, frame):
    payload=dict(frame)
    kind=payload.get("type","")
    r=c.execute("SELECT COALESCE(MAX(event_id),0)+1 AS n FROM events WHERE channel_id=0").fetchone()
    eid=int(r["n"])
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(0,?,?,?)",(eid,kind,json.dumps(payload)))
    return eid, payload

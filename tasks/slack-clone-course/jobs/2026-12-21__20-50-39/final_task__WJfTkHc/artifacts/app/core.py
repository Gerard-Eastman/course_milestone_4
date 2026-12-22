import os, sqlite3, json, base64, re, hashlib, secrets
from aiohttp import web
routes=web.RouteTableDef()
def response(obj,status=200):
    return web.json_response(obj,status=status)
from datetime import datetime, timezone

DB_PATH = "/app/data/huddle.db"
ON_COMMIT=[]
_EMITTED=False

def db():
    os.makedirs("/app/data", exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=10000")
    c.execute("PRAGMA journal_mode=WAL")
    return c

def tx():
    class T:
        def __enter__(self):
            self.c = db()
            global _EMITTED
            self.c.execute("BEGIN IMMEDIATE")
            _EMITTED=False
            return self.c
        def __exit__(self, typ, val, tb):
            if typ:
                self.c.rollback()
            else:
                self.c.commit()
                if _EMITTED:
                    for f in ON_COMMIT:
                        try: f()
                        except Exception: pass
            self.c.close()
    return T()

class AppError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)

def fail(status, msg):
    raise AppError(status, msg)

def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

def is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)

def as_id(x):
    if is_int(x): return x
    if isinstance(x, str) and re.fullmatch(r"[0-9]+", x): return int(x)
    return None

async def parse_body(request):
    raw = await request.read()
    if not raw: return {}
    try: obj = json.loads(raw)
    except Exception: fail(400, "invalid JSON")
    if not isinstance(obj, dict): fail(400, "body must be an object")
    return obj

def user_obj(r):
    if not r: return None
    return {k: r[k] for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}

def ws_obj(r):
    return {"id":r["id"],"slug":r["slug"],"name":r["name"],"owner_id":r["owner_id"],"join_mode":r["join_mode"]}

def channel_obj(r):
    return {"id":r["id"],"workspace_id":r["workspace_id"],"name":r["name"],"is_private":bool(r["is_private"]),"is_dm":bool(r["is_dm"]),"topic":r["topic"] or "","is_archived":bool(r["is_archived"])}

def role_of(c, workspace_id, user_id):
    r=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?", (workspace_id,user_id)).fetchone()
    return r["role"] if r else None

def can_reach(c, channel_id, user_id):
    ch=c.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not ch: return False
    if can_access(c,channel_id,user_id): return True
    if ch["is_dm"] or ch["is_private"]: return False
    ws=c.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    return ws["join_mode"]=="open" and role_of(c,ch["workspace_id"],user_id) is None

def need_access(c, channel_id, user_id):
    if not can_access(c,channel_id,user_id): fail(403,"forbidden")
def can_access(c, channel_id, user_id):
    ch=c.execute("SELECT * FROM channels WHERE id=?", (channel_id,)).fetchone()
    if not ch: return None
    if ch["is_dm"]:
        return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id,user_id)).fetchone() is not None
    if c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel_id,user_id)).fetchone(): return True
    return (not ch["is_private"] and role_of(c,ch["workspace_id"],user_id) in ("owner","admin","member"))

def head(c, channel_id):
    r=c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (channel_id,)).fetchone()
    return r["n"]

def enc_cursor(name, last_id):
    return base64.urlsafe_b64encode(json.dumps({"list":name,"id":last_id},separators=(",",":")).encode()).decode().rstrip("=")

def dec_cursor(value, name):
    if not value: return None
    try:
        s=value+"="*((4-len(value)%4)%4)
        x=json.loads(base64.urlsafe_b64decode(s).decode())
        if x.get("list") != name or not is_int(x.get("id")) or x.get("id") <= 0: fail(400,"invalid cursor")
        return x["id"]
    except AppError: raise
    except Exception: fail(400,"invalid cursor")

def read_state(c, user_id, channel_id):
    r=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(user_id,channel_id)).fetchone()
    last=int(r["last_read_event_id"]) if r else 0
    rows=c.execute("SELECT event_id FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?",(channel_id,last)).fetchall()
    mentions=c.execute("SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND x.user_id=?",(channel_id,last,user_id)).fetchone()["n"]
    return {"channel_id":int(channel_id),"last_read_event_id":last,"unread_count":len(rows),"mention_count":int(mentions)}

def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}

def files_of(c, message_id):
    return [file_obj(r) for r in c.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(message_id,)).fetchall()]

def message_obj(c, row):
    if not row: return None
    author=c.execute("SELECT * FROM users WHERE id=?", (row["author_id"],)).fetchone()
    reactions=[]
    for r in c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(row["id"],)):
        item=next((x for x in reactions if x["emoji"]==r["emoji"]),None)
        if item is None:
            item={"emoji":r["emoji"],"count":0,"user_ids":[]}
            reactions.append(item)
        item["user_ids"].append(int(r["user_id"]))
        item["count"]=len(item["user_ids"])
    mids=[x["user_id"] for x in c.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(row["id"],))]
    return {"id":row["id"],"channel_id":row["channel_id"],"author_id":row["author_id"],"author":user_obj(author),"body":row["body"],"parent_id":row["parent_id"],"reply_count":c.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(row["id"],)).fetchone()["n"],"created_at":row["created_at"],"edited_at":row["edited_at"],"files":files_of(c,row["id"]),"reactions":reactions,"mentions":mids}

def resolve_mentions(c, body, author_id, workspace_id, channel_id):
    out=[]
    for handle in re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])", body):
        ids=[]
        g=c.execute("SELECT id FROM groups WHERE workspace_id=? AND handle=?",(workspace_id,handle)).fetchone()
        if g:
            ids=[x["user_id"] for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],)) if is_ch_member(c,channel_id,x["user_id"])]
        elif handle.split("-",1)[0]=="channel":
            ids=[x["user_id"] for x in c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(channel_id,))]
        elif handle.split("-",1)[0]=="here":
            ids=[x["user_id"] for x in c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(channel_id,)) if c.execute("SELECT 1 FROM presence WHERE user_id=?",(x["user_id"],)).fetchone()]
        else:
            u=c.execute("SELECT id FROM users WHERE username=?",(handle.split("-",1)[0],)).fetchone()
            if u and role_of(c,workspace_id,u["id"]): ids=[u["id"]]
        for uid in ids:
            if uid!=author_id and uid not in out: out.append(uid)
    return out

def emit(c, channel_id, kind, fields):
    global _EMITTED
    _EMITTED=True
    eid=head(c,channel_id)+1
    payload={"type":kind,"event_id":eid,"channel_id":channel_id}
    payload.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(channel_id,eid,kind,json.dumps(payload)))
    return eid, payload

def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120000)

def new_token():
    return secrets.token_urlsafe(32)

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
    return c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (cid,uid)).fetchone() is not None

def not_archived(ch):
    if ch["is_archived"]: fail(423,"channel is archived")

def member_obj(c, wsid, uid):
    r=c.execute("SELECT m.role,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?",(wsid,uid)).fetchone()
    if not r: return None
    return {"user_id":r["id"],"role":r["role"],"username":r["username"],"display_name":r["display_name"],"user":user_obj(r)}

def invitation_obj(r):
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":r["expires_at"],"invited_user_id":r["invited_user_id"],"created_by":int(r["created_by"]),"created_at":r["created_at"]}

def emit_global(c, frame):
    r=c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0").fetchone()
    eid=int(r["n"])+1
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(0,?,?,?)",(eid,frame["type"],json.dumps(frame)))
    return eid

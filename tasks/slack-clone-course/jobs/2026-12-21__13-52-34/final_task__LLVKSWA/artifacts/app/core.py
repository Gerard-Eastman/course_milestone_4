import asyncio, base64, hashlib, json, os, re, secrets, sqlite3
ON_COMMIT=[]
_COMMIT_FLAG=False
from datetime import datetime, timezone
def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120000).hex()
def new_token():
    return secrets.token_urlsafe(32)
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
class Tx:
    def __enter__(self):
        global _COMMIT_FLAG
        _COMMIT_FLAG=False
        db().execute("BEGIN IMMEDIATE")
        return db()
    def __exit__(self, typ, val, tb):
        global _COMMIT_FLAG
        if typ:
            db().execute("ROLLBACK")
        else:
            db().execute("COMMIT")
            if _COMMIT_FLAG:
                for fn in ON_COMMIT:
                    try: fn()
                    except Exception: pass
def tx():
    return Tx()
class AppFail(Exception):
    def __init__(self, status, msg):
        self.status, self.msg = status, msg
def fail(status, msg):
    raise AppFail(status, msg)
def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def parse_body(request):
    async def inner():
        raw = await request.read()
        if not raw: return {}
        try: value = json.loads(raw)
        except Exception: fail(400, "invalid JSON")
        if not isinstance(value, dict): fail(400, "body must be an object")
        return value
    return inner()
def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)
def as_id(v):
    if is_int(v): return v
    if isinstance(v, str) and v.isdigit(): return int(v)
    return None
def user_obj(r):
    if not r: return None
    return {k: (r[k] if r[k] is not None else "") for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
def user_by_id(uid):
    return db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
def ws_obj(r):
    return {k:r[k] for k in ("id","slug","name","owner_id","join_mode")}
def channel_obj(r):
    return {"id":r["id"],"workspace_id":r["workspace_id"],"name":r["name"],"topic":r["topic"] or "", "is_private":bool(r["is_private"]), "is_dm":bool(r["is_dm"]), "is_archived":bool(r["is_archived"])}
def role_of(uid, wid):
    r=db().execute("SELECT role FROM members WHERE user_id=? AND workspace_id=?", (uid,wid)).fetchone()
    return r["role"] if r else None
def can_access(uid, cid):
    return db().execute("SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?", (uid,cid)).fetchone() is not None
def head(cid):
    r=db().execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (cid,)).fetchone()
    return r["n"]
def emit(c, cid, kind, fields):
    global _COMMIT_FLAG
    eid=head(cid)+1
    frame={"type":kind,"event_id":eid,"channel_id":cid,**fields}
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(cid,eid,kind,json.dumps(frame)))
    _COMMIT_FLAG=True
    return frame
def emit_global(c, frame):
    global _COMMIT_FLAG
    eid=head(0)+1
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(0,eid,frame.get("type","user.updated"),json.dumps(frame)))
    _COMMIT_FLAG=True
    return frame
def enc_cursor(name, last):
    return base64.urlsafe_b64encode(json.dumps({"list":name,"last":last},separators=(",",":")).encode()).decode().rstrip("=")
def dec_cursor(cur, name):
    if not cur: return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+"="*((4-len(cur)%4)%4)))
        if x.get("list") != name or not is_int(x.get("last")): fail(400,"invalid cursor")
        return x["last"]
    except AppFail: raise
    except Exception: fail(400,"invalid cursor")
def read_state(uid,cid):
    r=db().execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?", (uid,cid)).fetchone()
    last=r["last_read_event_id"] if r else 0
    return {"channel_id":cid,"last_read_event_id":last,"unread_count":0,"mention_count":0}
def resolve_mentions(body, channel_id, author_id):
    ch=get_channel(channel_id); out=[]
    tokens=[]
    for match in re.finditer(r"@([A-Za-z0-9_-]+)",body):
        left=body[match.start()-1] if match.start() else ""
        right=body[match.end()] if match.end()<len(body) else ""
        if (left and (left.isalnum() or left=="_" or left=="@")) or (right and (right.isalnum() or right=="_" or right=="@")): continue
        tokens.append(match.group(1))
    for token in tokens:
        ids=[]
        g=db().execute("SELECT g.id FROM groups g WHERE g.workspace_id=? AND g.handle=?",(ch["workspace_id"],token)).fetchone()
        if g:
            ids=[x["user_id"] for x in db().execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],)).fetchall() if is_ch_member(x["user_id"],channel_id)]
        else:
            name=token.split("-",1)[0]
            if name=="channel":
                ids=[x["user_id"] for x in db().execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(channel_id,)).fetchall()]
            elif name=="here":
                ids=[x["user_id"] for x in db().execute("SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid",(channel_id,)).fetchall()]
            else:
                u=db().execute("SELECT id FROM users WHERE username=?",(name,)).fetchone()
                if u and role_of(u["id"],ch["workspace_id"]): ids=[u["id"]]
        for uid in ids:
            if uid!=author_id and uid not in out: out.append(uid)
    return out

def read_state(uid,cid):
    r=db().execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone()
    last=int(r["last_read_event_id"]) if r else 0
    q=db().execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND COALESCE(event_id,0)>?",(cid,last)).fetchone()["n"]
    m=db().execute("SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(m.event_id,0)>? AND x.user_id=?",(cid,last,uid)).fetchone()["n"]
    return {"channel_id":int(cid),"last_read_event_id":last,"unread_count":int(q),"mention_count":int(m)}
def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}
def files_of(mid):
    return [file_obj(x) for x in db().execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(mid,)).fetchall()]
def get_ws(slug):
    r=db().execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not r: fail(404,"workspace not found")
    return r
def get_channel(cid):
    r=db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: fail(404,"channel not found")
    return r
def is_ch_member(uid,cid):
    return db().execute("SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone() is not None
def not_archived(ch):
    if ch["is_archived"]: fail(423,"channel is archived")
    return ch
def can_access(uid,cid):
    ch=get_channel(cid)
    if is_ch_member(uid,cid): return True
    if ch["is_dm"]: return False
    return not ch["is_private"] and role_of(uid,ch["workspace_id"]) in ("owner","admin","member")
def need_access(uid,cid):
    if not can_access(uid,cid): fail(403,"forbidden")
def member_obj(r):
    u=user_obj(user_by_id(r["user_id"]))
    return {"user_id":r["user_id"],"role":r["role"],"username":u["username"],"display_name":u["display_name"],"user":u}
def invitation_obj(r):
    exp=r["expires_at"]
    out=None
    if exp is not None:
        from datetime import datetime, timezone
        out=datetime.fromtimestamp(float(exp),timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":out,"invited_user_id":r["invited_user_id"],"created_by":int(r["created_by"]),"created_at":r["created_at"]}
def message_obj(r):
    author=user_obj(user_by_id(r["author_id"]))
    reactions=[]
    for x in db().execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(r["id"],)).fetchall():
        z=next((a for a in reactions if a["emoji"]==x["emoji"]),None)
        if z is None:
            z={"emoji":x["emoji"],"count":0,"user_ids":[]}
            reactions.append(z)
        z["count"]+=1
        z["user_ids"].append(x["user_id"])
    mentions=[x["user_id"] for x in db().execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(r["id"],)).fetchall()]
    replies=db().execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(r["id"],)).fetchone()["n"]
    return {"id":r["id"],"channel_id":r["channel_id"],"author_id":r["author_id"],"author":author,"body":r["body"],"parent_id":r["parent_id"],"reply_count":int(replies),"created_at":r["created_at"],"edited_at":r["edited_at"],"files":files_of(r["id"]),"reactions":reactions,"mentions":mentions}

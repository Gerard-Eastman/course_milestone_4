import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB_PATH = "/app/data/huddle.db"
def db():
    os.makedirs("/app/data", exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c
def tx(c):
    class T:
        def __enter__(self):
            c.execute("BEGIN IMMEDIATE")
            return c
        def __exit__(self, typ, val, tb):
            c.execute("ROLLBACK" if typ else "COMMIT")
    return T()
class Failure(Exception):
    def __init__(self, status, msg):
        self.status, self.msg = status, msg
def fail(status, msg):
    raise Failure(status, msg)
def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)
def as_id(x):
    if is_int(x) and x > 0: return x
    if isinstance(x, str) and x.isdigit() and int(x) > 0: return int(x)
    return None
async def parse_body(req):
    if not req.body_exists:
        return {}
    raw = await req.read()
    if not raw:
        return {}
    try: v = json.loads(raw)
    except Exception: fail(400, "invalid JSON")
    if not isinstance(v, dict): fail(400, "body must be an object")
    return v
def user_obj(r):
    return {"id":int(r["id"]), "username":r["username"], "display_name":r["display_name"], "timezone":r["timezone"], "avatar_url":r["avatar_url"], "status_text":r["status_text"], "status_emoji":r["status_emoji"]}
def ws_obj(r):
    return {"id":int(r["id"]), "slug":r["slug"], "name":r["name"], "owner_id":int(r["owner_id"]), "join_mode":r["join_mode"]}
def channel_obj(r):
    return {"id":int(r["id"]), "workspace_id":int(r["workspace_id"]), "name":r["name"], "topic":r["topic"] or "", "is_private":bool(r["is_private"]), "is_dm":bool(r["is_dm"]), "is_archived":bool(r["is_archived"])}
def role_of(c, wid, uid):
    r=c.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?", (wid,uid)).fetchone()
    return r["role"] if r else None
def can_access(c, channel, uid):
    if not channel: return False
    if c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?", (channel["id"],uid)).fetchone():
        return True
    if channel["is_dm"] or channel["is_private"]: return False
    role=role_of(c,channel["workspace_id"],uid)
    return role in ("owner","admin","member")
def head(c, channel_id):
    r=c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?", (channel_id,)).fetchone()
    return int(r["n"])
def emit(c, channel_id, kind, fields):
    eid=head(c,channel_id)+1
    p={"type":kind,"event_id":eid,"channel_id":int(channel_id)}
    p.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)", (channel_id,eid,kind,json.dumps(p,separators=(",",":"))))
    return eid,p
def enc_cursor(name, value):
    return base64.urlsafe_b64encode(json.dumps({"list":name,"id":int(value)},separators=(",",":")).encode()).decode().rstrip("=")
def dec_cursor(cur, name):
    if not cur: return None
    try:
        raw=cur+"="*((4-len(cur)%4)%4)
        x=json.loads(base64.urlsafe_b64decode(raw))
        if x.get("list") != name or not is_int(x.get("id")): raise ValueError()
        return x["id"]
    except Exception: fail(400,"invalid cursor")
def read_state(c, uid, cid):
    r=c.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?", (uid,cid)).fetchone()
    last=int(r["last_read_event_id"]) if r else 0
    rows=c.execute("SELECT m.event_id FROM messages m WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>?",(cid,last)).fetchall()
    unread=len(rows)
    mention=c.execute("SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND x.user_id=?",(cid,last,uid)).fetchone()["n"]
    return {"channel_id":int(cid),"last_read_event_id":last,"unread_count":int(unread),"mention_count":int(mention)}
def message_obj(c, r):
    author=c.execute("SELECT * FROM users WHERE id=?", (r["author_id"],)).fetchone()
    reactions=[]
    emojis=[]
    for x in c.execute("SELECT emoji FROM reactions WHERE message_id=? ORDER BY rowid",(r["id"],)):
        if x["emoji"] not in emojis: emojis.append(x["emoji"])
    for emoji in emojis:
        users=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid",(r["id"],emoji))]
        reactions.append({"emoji":emoji,"count":len(users),"user_ids":users})
    mids=[int(x["user_id"]) for x in c.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(r["id"],))]
    replies=c.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(r["id"],)).fetchone()["n"]
    return {"id":int(r["id"]),"channel_id":int(r["channel_id"]),"author_id":int(r["author_id"]),"author":user_obj(author),"body":r["body"],"parent_id":r["parent_id"],"reply_count":int(replies),"created_at":r["created_at"],"edited_at":r["edited_at"],"files":files_of(c,r["id"]),"reactions":reactions,"mentions":mids}
def resolve_mentions(c, body, author_id, workspace_id, channel_id):
    out=[]
    for token in re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body):
        ids=[]
        g=c.execute("SELECT id FROM groups WHERE workspace_id=? AND handle=?",(workspace_id,token)).fetchone()
        if g:
            ids=[x["user_id"] for x in c.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],))]
        else:
            name=token.split("-",1)[0]
            if name=="channel":
                ids=[x["user_id"] for x in c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(channel_id,))]
            elif name=="here":
                ids=[x["user_id"] for x in c.execute("SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid",(channel_id,))]
            else:
                u=c.execute("SELECT id FROM users WHERE username=?",(name,)).fetchone()
                if u and c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(workspace_id,u["id"])).fetchone(): ids=[u["id"]]
        for i in ids:
            if int(i)!=int(author_id) and int(i) not in out: out.append(int(i))
    return out

def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}
def files_of(c, mid):
    return [file_obj(r) for r in c.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(mid,)).fetchall()]

def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}
def files_of(c, mid):
    return [file_obj(r) for r in c.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(mid,)).fetchall()]

def emit_global(c, frame):
    eid=head(c,0)+1
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(0,?,?,?)",(eid,frame["type"],json.dumps(frame,separators=(",",":"))))
    return eid,frame

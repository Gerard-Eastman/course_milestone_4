import asyncio, base64, hashlib, hmac, json, os, re, secrets, sqlite3, traceback
from datetime import datetime, timezone
DB_PATH = "/app/data/huddle.db"
class AppError(Exception):
    def __init__(self, status, msg): self.status, self.msg = status, msg
def fail(status, msg): raise AppError(status, msg)
def db():
    os.makedirs("/app/data", exist_ok=True)
    c = sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c
CONN = db()
ON_COMMIT=[]
_COMMITTED=False
def tx():
    class T:
        def __enter__(self):
            global _COMMITTED
            _COMMITTED=False
            CONN.execute("BEGIN IMMEDIATE"); return CONN
        def __exit__(self, typ, val, tb):
            global _COMMITTED
            if typ:
                CONN.execute("ROLLBACK")
            else:
                CONN.execute("COMMIT")
                if _COMMITTED:
                    for fn in list(ON_COMMIT):
                        try: fn()
                        except Exception: pass
    return T()
def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:23] + "Z"
def is_int(x): return isinstance(x, int) and not isinstance(x, bool)
def as_id(x):
    try: return int(x) if (is_int(x) or isinstance(x, str) and x.isdigit()) else None
    except: return None
def parse_body(raw):
    if not raw: return {}
    try: x = json.loads(raw)
    except: fail(400, "invalid JSON")
    if not isinstance(x, dict): fail(400, "body must be an object")
    return x
def req_str(o, k):
    if k not in o or not isinstance(o[k], str) or not o[k]: fail(400, "invalid "+k)
    return o[k]
def user_obj(r):
    return {"id":r["id"],"username":r["username"],"display_name":r["display_name"],"timezone":r["timezone"],"avatar_url":r["avatar_url"],"status_text":r["status_text"],"status_emoji":r["status_emoji"]}
def ws_obj(r): return {"id":r["id"],"slug":r["slug"],"name":r["name"],"owner_id":r["owner_id"],"join_mode":r["join_mode"],"created_at":r["created_at"]}
def channel_obj(r):
    return {"id":r["id"],"workspace_id":r["workspace_id"],"name":r["name"],"is_private":bool(r["is_private"]),"is_dm":bool(r["is_dm"]),"topic":r["topic"],"is_archived":bool(r["is_archived"])}
def role_of(uid, wid):
    r=CONN.execute("SELECT role FROM members WHERE user_id=? AND workspace_id=?",(uid,wid)).fetchone()
    return r["role"] if r else None
def can_access(uid, cid, write=False):
    c=CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not c: fail(404,"channel not found")
    if write and c["is_archived"]: fail(423,"channel is archived")
    if c["is_dm"]:
        ok=CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone()
    else:
        ok=CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone()
        if not ok and not c["is_private"] and role_of(uid,c["workspace_id"]) in ("owner","admin","member"): ok=True
    if not ok: fail(403,"forbidden")
    return c
def auth_token(token):
    if not token: return None
    r=CONN.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone()
    return r
def can_reach(channel, uid):
    if channel["is_dm"] or channel["is_private"]:
        return bool(CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(channel["id"],uid)).fetchone())
    if CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(channel["id"],uid)).fetchone(): return True
    role=role_of(uid,channel["workspace_id"])
    if role in ("owner","admin","member"): return True
    w=CONN.execute("SELECT join_mode FROM workspaces WHERE id=?",(channel["workspace_id"],)).fetchone()
    return bool(w and w["join_mode"]=="open" and not role)
def can_read_file(f, uid):
    if f["uploader_id"]==uid: return True
    r=CONN.execute("SELECT m.*,c.* FROM attachments a JOIN messages m ON m.id=a.message_id JOIN channels c ON c.id=m.channel_id WHERE a.file_id=? AND m.deleted=0",(f["id"],)).fetchone()
    return bool(r and can_access(uid,r["channel_id"]))
def scrub_events(c, message):
    import json
    for e in c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=?",(message["channel_id"],message["event_id"])).fetchall():
        try:
            frame=json.loads(e["payload"])
            if frame.get("message",{}).get("id")==message["id"]:
                frame["message"]["body"]=""; frame["message"]["files"]=[]
                c.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(frame,separators=(",",":")),e["seq"]))
        except Exception: pass
def head(cid):
    r=CONN.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?",(cid,)).fetchone()
    return r["n"]
def emit(c, cid, kind, fields):
    global _COMMITTED
    _COMMITTED=True
    eid=head(cid)+1
    frame={"type":kind,"event_id":eid,"channel_id":cid}; frame.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(cid,eid,kind,json.dumps(frame,separators=(",",":"))))
    return eid, frame
def enc_cursor(name, last):
    return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip("=")
def dec_cursor(cur,name):
    if not cur: return None
    try:
        s=cur+"="*(-len(cur)%4); x=json.loads(base64.urlsafe_b64decode(s))
        if not isinstance(x,list) or len(x)!=2 or x[0]!=name or not is_int(x[1]): fail(400,"invalid cursor")
        return x[1]
    except AppError: raise
    except: fail(400,"invalid cursor")
def read_state(uid,cid):
    r=CONN.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone()
    last=r["last_read_event_id"] if r else 0
    rows=CONN.execute("SELECT COUNT(*) n FROM messages m WHERE m.channel_id=? AND m.deleted=0 AND m.event_id IS NOT NULL AND m.event_id>?",(cid,last)).fetchone()["n"]
    if rows == 0:
        rows=CONN.execute("SELECT COUNT(*) n FROM events e WHERE e.channel_id=? AND e.event_id>? AND e.kind IN ('message.created','message.reply') AND EXISTS (SELECT 1 FROM messages m WHERE m.id=json_extract(e.payload,'$.message.id') AND m.deleted=0)",(cid,last)).fetchone()["n"]
    mentions=CONN.execute("SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND x.user_id=?",(cid,last,uid)).fetchone()["n"]
    return {"channel_id":cid,"last_read_event_id":last,"unread_count":int(rows),"mention_count":int(mentions)}
def resolve_mentions(body, uid, wid, cid):
    ids=[]
    for token in re.findall(r"(?<![\w@.])@([A-Za-z0-9_-]+)(?![\w@.])",body):
        base=token.split("-",1)[0]
        if base in ("channel","here"):
            rows=CONN.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(cid,)).fetchall()
            for x in rows:
                if x["user_id"]!=uid and x["user_id"] not in ids and (base=="channel" or CONN.execute("SELECT 1 FROM presence WHERE user_id=?",(x["user_id"],)).fetchone()): ids.append(x["user_id"])
            continue
        g=CONN.execute("SELECT id FROM groups WHERE workspace_id=? AND handle=?",(wid,token)).fetchone()
        if g:
            rows=CONN.execute("SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid",(g["id"],)).fetchall()
            for x in rows:
                if x["user_id"]!=uid and x["user_id"] not in ids and CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,x["user_id"])).fetchone(): ids.append(x["user_id"])
            continue
        r=CONN.execute("SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE u.username=? AND m.workspace_id=?",(base,wid)).fetchone()
        if r and r["id"]!=uid and r["id"] not in ids: ids.append(r["id"])
    return ids
def message_obj(r):
    if not r: return None
    a=CONN.execute("SELECT * FROM users WHERE id=?",(r["author_id"],)).fetchone()
    replies=CONN.execute("SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0",(r["id"],)).fetchone()["n"]
    rx=[]
    emojis=CONN.execute("SELECT emoji FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)",(r["id"],)).fetchall()
    for ex in emojis:
        users=CONN.execute("SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid",(r["id"],ex["emoji"])).fetchall()
        rx.append({"emoji":ex["emoji"],"count":len(users),"user_ids":[x["user_id"] for x in users]})
    return {"id":r["id"],"channel_id":r["channel_id"],"author_id":r["author_id"],"author":user_obj(a),"body":r["body"],"parent_id":r["parent_id"],"reply_count":replies,"created_at":r["created_at"],"edited_at":r["edited_at"],"files":[{"id":f["id"],"uploader_id":f["uploader_id"],"filename":f["filename"],"content_type":f["content_type"],"size":f["size"],"created_at":f["created_at"]} for f in CONN.execute("SELECT f.* FROM files f JOIN attachments a ON a.file_id=f.id WHERE a.message_id=? ORDER BY a.rowid",(r["id"],))],"reactions":rx,"mentions":[x["user_id"] for x in CONN.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(r["id"],))]}

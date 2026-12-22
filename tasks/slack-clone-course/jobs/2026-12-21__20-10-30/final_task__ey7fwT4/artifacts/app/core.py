import os, sqlite3, json, base64, hashlib, hmac, secrets, re
from datetime import datetime, timezone
DB_PATH="/app/data/huddle.db"
def db():
    os.makedirs("/app/data",exist_ok=True)
    c=sqlite3.connect(DB_PATH,timeout=10,isolation_level=None,check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c
_CONN=db()
ON_COMMIT=[]
_EMITTED=False
def tx():
    class T:
        def __enter__(self):
            _CONN.execute("BEGIN IMMEDIATE"); return _CONN
        def __exit__(self,t,v,b):
            if t: _CONN.execute("ROLLBACK")
            else:
                _CONN.execute("COMMIT")
                global _EMITTED
                if _EMITTED:
                    _EMITTED=False
                    for fn in list(ON_COMMIT):
                        try: fn()
                        except Exception: pass
    return T()
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def is_int(v): return isinstance(v,int) and not isinstance(v,bool)
def as_id(v): return int(v) if (is_int(v) or isinstance(v,str) and v.isdigit()) else None
def parse_body(raw):
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,"invalid JSON")
    if not isinstance(x,dict): fail(400,"body must be an object")
    return x
def head(c,channel_id):
    r=c.execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?",(channel_id,)).fetchone()
    return int(r["n"])
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({"list":name,"last":int(last)},separators=(",",":")).encode()).decode().rstrip("=")
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+"="*((4-len(cur)%4)%4)))
        if x.get("list")!=name or not is_int(x.get("last")): raise ValueError()
        return x["last"]
    except Exception: fail(400,"invalid cursor")
def user_obj(r):
    return {"id":int(r["id"]),"username":r["username"],"display_name":r["display_name"],"timezone":r["timezone"],"avatar_url":r["avatar_url"],"status_text":r["status_text"],"status_emoji":r["status_emoji"]}
def ws_obj(r):
    return {"id":int(r["id"]),"slug":r["slug"],"name":r["name"],"owner_id":int(r["owner_id"]),"join_mode":r["join_mode"]}
def channel_obj(r):
    return {"id":int(r["id"]),"workspace_id":int(r["workspace_id"]),"name":r["name"],"is_private":bool(r["is_private"]),"is_dm":bool(r["is_dm"]),"topic":r["topic"],"is_archived":bool(r["is_archived"])}
def role_of(uid,wid):
    r=_CONN.execute("SELECT role FROM members WHERE user_id=? AND workspace_id=?",(uid,wid)).fetchone()
    return r["role"] if r else None
def can_access(uid,cid):
    r=_CONN.execute("SELECT c.*,m.user_id cm FROM channels c LEFT JOIN channel_members m ON m.channel_id=? AND m.user_id=? WHERE c.id=?",(cid,uid,cid)).fetchone()
    if not r:return False
    if r["cm"] is not None:return True
    if r["is_dm"]:return False
    return role_of(uid,r["workspace_id"]) in ("owner","admin","member") and not r["is_private"]
def file_obj(r):
    return {"id":int(r["id"]),"uploader_id":int(r["uploader_id"]),"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}
def files_of(mid):
    return [file_obj(x) for x in _CONN.execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(mid,)).fetchall()]
def can_reach(channel,uid):
    if can_access(uid,channel["id"]): return True
    if channel["is_dm"] or channel["is_private"]: return False
    w=_CONN.execute("SELECT * FROM workspaces WHERE id=?",(channel["workspace_id"],)).fetchone()
    return w is not None and w["join_mode"]=="open" and role_of(uid,channel["workspace_id"]) is None
def can_read_file(r,uid):
    if int(r["uploader_id"])==int(uid): return True
    if r["message_id"] is None: return False
    m=_CONN.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(r["message_id"],)).fetchone()
    return bool(m and can_access(uid,m["channel_id"]))
def scrub_events(c,m):
    if m["event_id"] is None: return
    rows=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=?",(m["channel_id"],m["event_id"])).fetchall()
    for row in rows:
        try:
            frame=json.loads(row["payload"])
            if frame.get("message",{}).get("id")==m["id"]:
                frame["message"]["body"]=""; frame["message"]["files"]=[]
                c.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(frame),row["seq"]))
        except Exception: pass
def message_obj(r):
    if not r:return None
    author=_CONN.execute("SELECT * FROM users WHERE id=?",(r["author_id"],)).fetchone()
    reacts=[]
    seen=set()
    for x in _CONN.execute("SELECT emoji FROM reactions WHERE message_id=? ORDER BY rowid",(r["id"],)):
        if x["emoji"] in seen: continue
        seen.add(x["emoji"])
        us=[int(y["user_id"]) for y in _CONN.execute("SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid",(r["id"],x["emoji"]))]
        reacts.append({"emoji":x["emoji"],"count":len(us),"user_ids":us})
    stored=[int(x["user_id"]) for x in _CONN.execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(r["id"],))]
    by_name={x["id"]:x["username"] for x in _CONN.execute("SELECT id,username FROM users WHERE id IN (%s)"%(",".join("?"*len(stored))),stored)} if stored else {}
    mentions=[]; used=set()
    for mt in re.finditer(r"(?<![\\w@])@([A-Za-z0-9_]+)(?![\\w@])",r["body"]):
        name=mt.group(1)
        candidates=stored if name=="channel" else [uid for uid,un in by_name.items() if un==name]
        for uid in candidates:
            if uid not in used: used.add(uid); mentions.append(uid)
    for uid in stored:
        if uid not in used: mentions.append(uid)
    files=files_of(r["id"])
    return {"id":int(r["id"]),"channel_id":int(r["channel_id"]),"author_id":int(r["author_id"]),"author":user_obj(author),"body":r["body"],"parent_id":r["parent_id"],"reply_count":_CONN.execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(r["id"],)).fetchone()["n"],"created_at":r["created_at"],"edited_at":r["edited_at"],"files":files,"reactions":reacts,"mentions":mentions}
def read_state(uid,cid):
    r=_CONN.execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone()
    last=int(r["last_read_event_id"]) if r else 0
    unread=_CONN.execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?",(cid,last)).fetchone()["n"]
    mention_count=_CONN.execute("SELECT COUNT(DISTINCT x.id) n FROM mentions m JOIN messages x ON x.id=m.message_id WHERE m.user_id=? AND x.channel_id=? AND x.deleted=0 AND x.event_id>?",(uid,cid,last)).fetchone()["n"]
    return {"channel_id":int(cid),"last_read_event_id":last,"unread_count":int(unread),"mention_count":int(mention_count)}
def resolve_mentions(c,body,author,cid):
    out=[]; seen=set()
    ch=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not ch:return out
    wid=ch["workspace_id"]
    for mt in re.finditer(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body):
        token=mt.group(1); rows=[]
        g=c.execute("SELECT id FROM groups WHERE workspace_id=? AND handle=?",(wid,token)).fetchone()
        if g:
            rows=c.execute("SELECT user_id FROM group_members WHERE group_id=? AND user_id IN (SELECT user_id FROM channel_members WHERE channel_id=?) ORDER BY pos ASC,rowid ASC",(g["id"],cid)).fetchall()
        else:
            name=token.split("-",1)[0]
            if name=="channel":
                rows=c.execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid ASC",(cid,)).fetchall()
            elif name=="here":
                rows=c.execute("SELECT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? GROUP BY cm.user_id ORDER BY MIN(cm.rowid) ASC",(cid,)).fetchall()
            else:
                rows=c.execute("SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE u.username=? AND m.workspace_id=?",(name,wid)).fetchall()
        for row in rows:
            uid=int(row[0])
            if uid!=author and uid not in seen: seen.add(uid); out.append(uid)
    return out
def emit(c,cid,kind,fields):
    eid=head(c,cid)+1
    payload={"type":kind,"event_id":eid,"channel_id":int(cid),**fields}
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(cid,eid,kind,json.dumps(payload)))
    global _EMITTED
    _EMITTED=True
    return eid,payload
def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(0,eid,frame["type"],json.dumps(frame)))
    global _EMITTED
    _EMITTED=True
    return eid,frame
def password_hash(password,salt):
    return hashlib.pbkdf2_hmac("sha256",password.encode(),salt,150000)
def user_by_id(uid):
    r=_CONN.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
    return user_obj(r) if r else None
def get_ws(slug):
    r=_CONN.execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not r: fail(404,"unknown workspace")
    return r
def get_channel(cid):
    r=_CONN.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: fail(404,"unknown channel")
    return r
def is_ch_member(uid,cid):
    return _CONN.execute("SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone() is not None
def member_obj(r):
    u=_CONN.execute("SELECT * FROM users WHERE id=?",(r["user_id"],)).fetchone()
    return {"user_id":int(r["user_id"]),"role":r["role"],"username":u["username"],"display_name":u["display_name"],"user":user_obj(u)}
def invitation_obj(r):
    exp=r["expires_at"]
    if exp is not None:
        try: exp=datetime.fromtimestamp(float(exp),timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
        except Exception: pass
    return {"code":r["code"],"workspace_id":int(r["workspace_id"]),"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":exp,"invited_user_id":int(r["invited_user_id"]) if r["invited_user_id"] is not None else None,"created_by":int(r["created_by"]),"created_at":r["created_at"]}

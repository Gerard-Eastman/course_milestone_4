import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB_PATH = "/app/data/huddle.db"
_conn = None
ON_COMMIT=[]
_EMITTED=False
def db():
    global _conn
    if _conn is None:
        os.makedirs("/app/data", exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA busy_timeout=10000")
    return _conn
class AppError(Exception):
    def __init__(self,status,msg): self.status,self.msg=status,msg
def fail(status,msg): raise AppError(status,msg)
def tx():
    class C:
        def __enter__(self):
            global _EMITTED
            _EMITTED=False
            db().execute("BEGIN IMMEDIATE"); return db()
        def __exit__(self,t,v,b):
            global _EMITTED
            if t:
                db().execute("ROLLBACK")
            else:
                db().execute("COMMIT")
                if _EMITTED:
                    for fn in list(ON_COMMIT):
                        try: fn()
                        except Exception: pass
            _EMITTED=False
    return C()
def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def is_int(v): return isinstance(v,int) and not isinstance(v,bool)
def as_id(v):
    if is_int(v): return v
    if isinstance(v,str) and v.isdigit(): return int(v)
    return None
def parse_body(request):
    raw = request._body if hasattr(request,"_body") else None
    if raw is None: return {}
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,"invalid JSON")
    if not isinstance(x,dict): fail(400,"body must be an object")
    return x
def user_obj(r):
    if not r: return None
    return {k:(r[k] if r[k] is not None else "") for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
def user_by_id(uid):
    return db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
def ws_obj(r):
    return {"id":r["id"],"slug":r["slug"],"name":r["name"],"owner_id":r["owner_id"],"join_mode":r["join_mode"]}
def channel_obj(r):
    return {"id":r["id"],"workspace_id":r["workspace_id"],"name":r["name"],"is_private":bool(r["is_private"]),"is_dm":bool(r["is_dm"]),"topic":r["topic"] or "","is_archived":bool(r["is_archived"])}
def role_of(uid,wid):
    r=db().execute("SELECT role FROM members WHERE user_id=? AND workspace_id=?",(uid,wid)).fetchone()
    return r["role"] if r else None
def can_access(uid,cid,write=False):
    c=db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not c: return False
    if c["is_dm"]:
        return bool(db().execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone())
    role=role_of(uid,c["workspace_id"])
    member=bool(db().execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(cid,uid)).fetchone())
    if member: return True
    if role not in ("owner","admin","member"): return False
    if c["is_private"]: return False
    return True
def need_access(uid,cid):
    if not can_access(uid,cid): fail(403,"forbidden")

def head(cid):
    r=db().execute("SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?",(cid,)).fetchone()
    return r["n"]
def emit(c,cid,kind,fields):
    eid=head(cid)+1
    frame={"type":kind,"event_id":eid,"channel_id":cid}
    frame.update(fields)
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(cid,eid,kind,json.dumps(frame,separators=(",",":"))))
    try:
        import notify
        notify.publish()
    except Exception:
        pass
    return eid,frame
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({"l":name,"i":last},separators=(",",":")).encode()).decode().rstrip("=")
def dec_cursor(value,name):
    if not value: return None
    try:
        x=json.loads(base64.urlsafe_b64decode(value+"="*((4-len(value)%4)%4)))
        if x.get("l")!=name or not is_int(x.get("i")): fail(400,"invalid cursor")
        return x["i"]
    except AppError: raise
    except Exception: fail(400,"invalid cursor")
def read_state(uid,cid):
    r=db().execute("SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone()
    last=r["last_read_event_id"] if r else 0
    mention=db().execute("SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions z ON z.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND z.user_id=?",(cid,last,uid)).fetchone()["n"]
    unread=db().execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?",(cid,last)).fetchone()["n"]
    return {"channel_id":cid,"last_read_event_id":last,"unread_count":int(unread),"mention_count":int(mention)}
def file_obj(r):
    return {"id":r["id"],"uploader_id":r["uploader_id"],"filename":r["filename"],"content_type":r["content_type"],"size":int(r["size"]),"created_at":r["created_at"]}
def files_of(mid):
    return [file_obj(x) for x in db().execute("SELECT * FROM files WHERE message_id=? ORDER BY pos",(mid,)).fetchall()]
def message_obj(r):
    u=user_by_id(r["author_id"])
    rs=db().execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(r["id"],)).fetchall()
    reactions=[]
    for z in rs:
        x=next((q for q in reactions if q["emoji"]==z["emoji"]),None)
        if x is None: x={"emoji":z["emoji"],"count":0,"user_ids":[]}; reactions.append(x)
        x["count"]+=1; x["user_ids"].append(z["user_id"])
    mentions=[x["user_id"] for x in db().execute("SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid",(r["id"],)).fetchall()]
    return {"id":r["id"],"channel_id":r["channel_id"],"author_id":r["author_id"],"author":user_obj(u),"body":"" if r["deleted"] else r["body"],"parent_id":r["parent_id"],"reply_count":db().execute("SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0",(r["id"],)).fetchone()["n"],"created_at":r["created_at"],"edited_at":r["edited_at"],"files":files_of(r["id"]),"reactions":reactions,"mentions":mentions}

def resolve_mentions(body,uid,wid,cid):
    out=[]
    c=db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    for token in re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body or ""):
        ids=[]
        g=db().execute("SELECT g.* FROM groups g WHERE g.workspace_id=? AND g.handle=?",(wid,token)).fetchone()
        if g:
            ids=[x["user_id"] for x in db().execute("SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=? ORDER BY gm.rowid",(g["id"],cid)).fetchall()]
        else:
            name=token.split("-",1)[0]
            if name=="channel":
                ids=[x["user_id"] for x in db().execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(cid,)).fetchall()]
            elif name=="here":
                ids=[x["user_id"] for x in db().execute("SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid",(cid,)).fetchall()]
            else:
                x=db().execute("SELECT id FROM users WHERE username=?",(name,)).fetchone()
                if x and role_of(x["id"],wid): ids=[x["id"]]
        for x in ids:
            if x!=uid and x not in out: out.append(x)
    return out
def get_ws(slug):
    r=db().execute("SELECT * FROM workspaces WHERE slug=?",(slug,)).fetchone()
    if not r: fail(404,"workspace not found")
    return r
def get_channel(cid):
    r=db().execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not r: fail(404,"channel not found")
    return r
def is_ch_member(uid,cid):
    return bool(db().execute("SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?",(uid,cid)).fetchone())
def not_archived(c):
    if c["is_archived"]: fail(423,"channel is archived")
def member_obj(r):
    u=user_by_id(r["user_id"]); o=user_obj(u)
    return {"user_id":r["user_id"],"role":r["role"],"username":o["username"],"display_name":o["display_name"],"user":o}
def invitation_obj(r):
    exp=r["expires_at"]; shown=None
    if exp is not None:
        shown=datetime.fromtimestamp(float(exp),timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
    return {"code":r["code"],"workspace_id":r["workspace_id"],"max_uses":int(r["max_uses"]),"uses":int(r["uses"]),"expires_at":shown,"invited_user_id":r["invited_user_id"],"created_by":r["created_by"],"created_at":r["created_at"]}
def emit_global(c,frame):
    global _EMITTED
    _EMITTED=True
    eid=head(0)+1
    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(0,eid,frame["type"],json.dumps(frame,separators=(",",":"))))
    try:
        import notify
        notify.publish()
    except Exception:
        pass
    return eid
def can_reach(c,uid):
    if can_access(uid,c["id"]): return True
    if c["is_private"] or c["is_dm"]: return False
    w=db().execute("SELECT join_mode FROM workspaces WHERE id=?",(c["workspace_id"],)).fetchone()
    return bool(w and w["join_mode"]=="open" and role_of(uid,c["workspace_id"]) is None)
def can_read_file(f,uid):
    if f["uploader_id"]==uid: return True
    if f["message_id"] is None: return False
    m=db().execute("SELECT * FROM messages WHERE id=?",(f["message_id"],)).fetchone()
    return bool(m and not m["deleted"] and can_access(uid,m["channel_id"]))
def scrub_events(c,m):
    rows=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=?",(m["channel_id"],m["event_id"] or 0)).fetchall()
    for r in rows:
        try:
            frame=json.loads(r["payload"])
            if frame.get("message",{}).get("id")==m["id"]:
                frame["message"]["body"]=""
                frame["message"]["files"]=[]
                c.execute("UPDATE events SET payload=? WHERE seq=?",(json.dumps(frame,separators=(",",":")),r["seq"]))
        except Exception: pass

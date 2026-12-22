import sqlite3, json, hashlib, secrets, base64, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
_conn=None
ON_COMMIT=[]
_EMITTED=False
def db():
    global _conn
    if _conn is None:
        _conn=sqlite3.connect(DB, isolation_level=None, check_same_thread=False, timeout=10)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA journal_mode=WAL')
        _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def tx():
    class C:
        def __enter__(self):
            global _EMITTED
            _EMITTED=False
            db().execute('BEGIN IMMEDIATE'); return db()
        def __exit__(self,t,v,b):
            global _EMITTED
            if t: db().execute('ROLLBACK')
            else:
                db().execute('COMMIT')
                if _EMITTED:
                    for f in ON_COMMIT:
                        try:f()
                        except Exception:pass
    return C()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(v): return isinstance(v,int) and not isinstance(v,bool)
def as_id(v):
    try:
        if isinstance(v,bool): return None
        n=int(v)
        return n if str(v).strip()==str(n) or isinstance(v,int) else n
    except: return None
def parse_body(data):
    if not data: return {}
    try:
        x=json.loads(data)
        if not isinstance(x,dict): fail(400,'body must be an object')
        return x
    except Failure: raise
    except: fail(400,'invalid JSON')
def user_obj(r):
    return {k:(r[k] if r[k] is not None else '') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def ws_obj(r): return {k:r[k] for k in ['id','slug','name','owner_id','join_mode','created_at']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived']),'created_by':r['created_by'],'created_at':r['created_at']}
def role_of(uid,wid):
    r=db().execute('select role from members where user_id=? and workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_reach(c,uid):
    if can_access(uid,c["id"]): return True
    if c["is_dm"] or c["is_private"]: return False
    w=db().execute("select * from workspaces where id=?",(c["workspace_id"],)).fetchone()
    return bool(w and w["join_mode"]=="open" and role_of(uid,w["id"]) is None)
def can_read_file(r,uid):
    if r["uploader_id"]==uid:return True
    if r["message_id"] is None:return False
    m=db().execute("select * from messages where id=?",(r["message_id"],)).fetchone()
    if not m or m["deleted"]:return False
    return can_access(uid,m["channel_id"])
def scrub_events(c,m):
    rows=c.execute("select seq,payload from events where channel_id=? and event_id>=?",(m["channel_id"],m["event_id"] or 0))
    for row in rows:
        try:
            frame=json.loads(row["payload"])
            msg=frame.get("message")
            if isinstance(msg,dict) and msg.get("id")==m["id"]:
                msg["body"]="";msg["files"]=[]
                c.execute("update events set payload=? where seq=?",(json.dumps(frame),row["seq"]))
        except: pass
def can_access(uid,cid):
    r=db().execute('select * from channels where id=?',(cid,)).fetchone()
    if not r: return None
    member=db().execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone() is not None
    if r['is_dm'] or r['is_private']: return member
    return member or role_of(uid,r['workspace_id']) in ('owner','admin','member')
def head(cid):
    r=db().execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()
    return r['n']
def emit(c,cid,kind,fields):
    global _EMITTED
    _EMITTED=True
    eid=head(cid)+1
    frame={'type':kind,'event_id':eid,'channel_id':cid}; frame.update(fields)
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(frame)))
    return eid
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        s=cur+'='*((4-len(cur)%4)%4); x=json.loads(base64.urlsafe_b64decode(s))
        if x[0]!=name or not is_int(x[1]): fail(400,'invalid cursor')
        return x[1]
    except Failure: raise
    except: fail(400,'invalid cursor')
def read_state(uid,cid):
    r=db().execute("select last_read_event_id from read_state where user_id=? and channel_id=?",(uid,cid)).fetchone()
    last=r["last_read_event_id"] if r else 0
    unread=db().execute("select count(*) from messages m join events e on e.channel_id=m.channel_id and e.event_id=m.event_id where m.channel_id=? and m.deleted=0 and e.event_id>?",(cid,last)).fetchone()[0]
    mention=db().execute("select count(distinct m.id) from messages m join events e on e.channel_id=m.channel_id and e.event_id=m.event_id join mentions x on x.message_id=m.id where m.channel_id=? and m.deleted=0 and e.event_id>? and x.user_id=?",(cid,last,uid)).fetchone()[0]
    return {"channel_id":cid,"last_read_event_id":last,"unread_count":unread,"mention_count":mention}

def resolve_mentions(body,uid,wid,cid):
    out=[]
    for token in re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",body):
        group=db().execute("select id from groups where workspace_id=? and handle=?",(wid,token)).fetchone()
        if group:
            ids=[x["user_id"] for x in db().execute("select gm.user_id from group_members gm join channel_members cm on cm.user_id=gm.user_id where gm.group_id=? and cm.channel_id=? order by gm.rowid",(group["id"],cid))]
        else:
            name=token.split("-",1)[0]
            if name=="channel":
                ids=[x["user_id"] for x in db().execute("select user_id from channel_members where channel_id=? order by rowid",(cid,))]
            elif name=="here":
                ids=[x["user_id"] for x in db().execute("select cm.user_id from channel_members cm join presence p on p.user_id=cm.user_id where cm.channel_id=? group by cm.user_id order by cm.rowid",(cid,))]
            else:
                r=db().execute("select id from users where username=?",(name,)).fetchone()
                ids=[r["id"]] if r and role_of(r["id"],wid) else []
        for x in ids:
            if x!=uid and x not in out: out.append(x)
    return out

def file_obj(r):
    return {"id":r["id"],"uploader_id":r["uploader_id"],"filename":r["filename"],"content_type":r["content_type"],"size":r["size"],"created_at":r["created_at"]}
def files_of(mid):
    return [file_obj(x) for x in db().execute("select * from files where message_id=? order by pos",(mid,))]
def file_obj(r):
    return {"id":r["id"],"uploader_id":r["uploader_id"],"filename":r["filename"],"content_type":r["content_type"],"size":r["size"],"created_at":r["created_at"]}
def files_of(mid):
    return [file_obj(x) for x in db().execute("select * from files where message_id=? order by pos",(mid,))]
def message_obj(r):
    if r['deleted']: body=''
    else: body=r['body']
    a=db().execute('select * from users where id=?',(r['author_id'],)).fetchone()
    reactions=[]
    for q in db().execute('select emoji,count(*) n,min(rowid) first from reactions where message_id=? group by emoji order by first',(r['id'],)):
        ids=[x['user_id'] for x in db().execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(r['id'],q['emoji']))]
        reactions.append({'emoji':q['emoji'],'count':q['n'],'user_ids':ids})
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(a),'body':body,'parent_id':r['parent_id'],'reply_count':db().execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':reactions,'mentions':[x['user_id'] for x in db().execute('select user_id from mentions where message_id=? order by rowid',(r['id'],))]}

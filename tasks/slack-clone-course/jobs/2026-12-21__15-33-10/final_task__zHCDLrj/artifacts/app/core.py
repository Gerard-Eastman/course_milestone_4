import asyncio, base64, hashlib, hmac, json, os, re, secrets, sqlite3
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
_conn=None
ON_COMMIT=[]
_EMITTED=False
def db():
    global _conn
    if _conn is None:
        os.makedirs('/app/data',exist_ok=True)
        _conn=sqlite3.connect(DB_PATH,check_same_thread=False,isolation_level=None)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA journal_mode=WAL')
        _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
class Tx:
    def __enter__(self):
        global _EMITTED
        _EMITTED=False
        db().execute('BEGIN IMMEDIATE'); return db()
    def __exit__(self,t,v,b):
        global _EMITTED
        if t:
            db().execute('ROLLBACK')
        else:
            db().execute('COMMIT')
            if _EMITTED:
                for fn in list(ON_COMMIT):
                    try: fn()
                    except Exception: pass
def tx(): return Tx()
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def parse_body(raw):
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be an object')
    return x
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def head(c,channel_id):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(channel_id,)).fetchone(); return r['n']
def user_obj(r):
    return {k:(r[k] if r[k] is not None else '') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws_obj(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode'],'created_at':r['created_at']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived']),'created_by':r['created_by'],'created_at':r['created_at']}
def role_of(c,wid,uid):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone(); return r['role'] if r else None
def can_access(c,ch,uid):
    if not ch: return False
    if ch['is_dm']: return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone())
    return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()) or (not ch['is_private'] and role_of(c,ch['workspace_id'],uid) in ('owner','admin','member'))
def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(x) for x in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,))]
def message_obj(c,r):
    u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    reactions=[]
    for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(r['id'],)):
        reactions.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]})
    files=files_of(c,r['id'])
    mids=[x['user_id'] for x in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],))]
    n=c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':n,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':reactions,'mentions':mids}
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({'list':name,'last':last},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x.get('list')!=name or not is_int(x.get('last')):fail(400,'invalid cursor')
        return x['last']
    except Failure:raise
    except Exception:fail(400,'invalid cursor')
def read_state(c,uid,cid):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':c.execute('SELECT COUNT(*) n FROM events WHERE channel_id=? AND event_id>?',(cid,last)).fetchone()['n'],'mention_count':c.execute('SELECT COUNT(*) n FROM mentions m JOIN messages x ON x.id=m.message_id WHERE m.user_id=? AND x.channel_id=? AND x.event_id>?',(uid,cid,last)).fetchone()['n']}
def not_archived(ch):
    if ch and ch['is_archived']: fail(423,'channel is archived')
    return ch
def resolve_mentions(c,body,wid,cid,author):
    found=[]
    ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        token=m.group(1)
        ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(wid,token)).fetchone()
        if g:
            ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],)) if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,x['user_id'])).fetchone()]
        else:
            name=token.split('-',1)[0]
            if name=='channel':
                ids=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,))]
            elif name=='here':
                ids=[x['user_id'] for x in c.execute('SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(cid,))]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
                if u and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,u['id'])).fetchone(): ids=[u['id']]
        for uid in ids:
            if uid!=author and uid not in found: found.append(uid)
    return found
def read_state(c,uid,cid):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    unread=c.execute('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(cid,last)).fetchone()['n']
    mention=c.execute('SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions mn ON mn.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND mn.user_id=? AND m.event_id>?',(cid,uid,last)).fetchone()['n']
    return {'channel_id':int(cid),'last_read_event_id':last,'unread_count':int(unread),'mention_count':int(mention)}
def hashpw(password,salt=None):
    salt=salt or secrets.token_bytes(16)
    return salt,hashlib.pbkdf2_hmac('sha256',password.encode(),salt,150000)
def emit(c,cid,kind,fields):
    global _EMITTED
    _EMITTED=True
    eid=head(c,cid)+1
    frame={'type':kind,'event_id':eid,'channel_id':cid}
    frame.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(frame,separators=(',',':'))))
    return eid,frame
def need_access(c,ch,uid):
    if not can_access(c,ch,uid):
        fail(403,'forbidden')
def user_by_id(c,uid):
    r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    if not r: fail(404,'user not found')
    return r
def member_obj(c,r):
    u=user_by_id(c,r['user_id'])
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def get_ws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def get_channel(c,cid):
    r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(c,cid,uid):
    return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone())
def reactions_of(c,mid):
    out=[]
    for r in c.execute('SELECT emoji FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(mid,)):
        ids=[x['user_id'] for x in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(mid,r['emoji']))]
        out.append({'emoji':r['emoji'],'count':len(ids),'user_ids':ids})
    return out
def store_mentions(c,mid,ids):
    c.execute('DELETE FROM mentions WHERE message_id=?',(mid,))
    for uid in ids:c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,uid))
def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type','global'),json.dumps(frame,separators=(',',':'))))
    return eid
def invitation_obj(r):
    exp=r['expires_at']
    if exp:
        try:
            exp=datetime.fromtimestamp(float(exp),timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
        except Exception:
            pass
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':exp,'invited_user_id':r['invited_user_id'],'created_by':int(r['created_by']),'created_at':r['created_at']}

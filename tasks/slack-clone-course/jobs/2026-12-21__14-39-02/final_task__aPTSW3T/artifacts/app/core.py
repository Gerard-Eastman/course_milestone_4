import sqlite3, os, json, base64, datetime, hashlib, secrets, re, socket
DB='/app/data/huddle.db'
_conn=None
def db():
    global _conn
    if _conn is None:
        os.makedirs('/app/data',exist_ok=True); _conn=sqlite3.connect(DB,check_same_thread=False,isolation_level=None)
        _conn.row_factory=sqlite3.Row; _conn.execute('PRAGMA journal_mode=WAL'); _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
def tx():
    class C:
        def __enter__(self):
            db().execute('BEGIN IMMEDIATE'); return db()
        def __exit__(self,t,v,b):
            db().execute('ROLLBACK' if t else 'COMMIT')
    return C()
def fail(status,msg): raise ValueError(status,msg)
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def parse_body(raw):
    if not raw:return {}
    try:
        x=json.loads(raw)
        if not isinstance(x,dict): raise Exception()
        return x
    except: fail(400,'invalid JSON')
def user_obj(r):
    return {k:(r[k] if r[k] is not None else '') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws_obj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
    r=db().execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(uid,cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r:return None
    if is_ch_member(uid,cid): return r
    if r['is_dm'] or r['is_private']: return None
    return r if role_of(uid,r['workspace_id']) in ('owner','admin','member') else None

def head(cid):
    r=db().execute('SELECT COALESCE(MAX(event_id),0) x FROM events WHERE channel_id=?',(cid,)).fetchone(); return r['x']
def emit(c,cid,kind,fields):
    eid=head(cid)+1; payload={'type':kind,'event_id':eid,'channel_id':cid}; payload.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(payload)))
    try:
        node=os.environ.get('NODE_ID','0'); msg=f'*3\r\n$7\r\nPUBLISH\r\n$6\r\nhuddle\r\n${len(node)}\r\n{node}\r\n'.encode()
        z=socket.create_connection(('127.0.0.1',6379),timeout=.05); z.sendall(msg); z.recv(64); z.close()
    except Exception: pass
    return eid,payload
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'===')); return x[1] if x[0]==name else None
    except:return None
def password(p,s=None):
    s=s or secrets.token_hex(16); return s,hashlib.pbkdf2_hmac('sha256',p.encode(),s.encode(),120000).hex()
def user_by_id(uid):
    return db().execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
def member_obj(r):
    u=user_by_id(r['user_id'])
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def get_ws(slug):
    r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def get_channel(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(uid,cid):
    return db().execute('SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone() is not None
def not_archived(ch):
    if ch['is_archived']: fail(423,'channel is archived')
    return ch
def invitation_obj(r):
    exp=r['expires_at']
    expires=None
    if exp is not None:
        try: expires=datetime.datetime.fromtimestamp(float(exp),datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
        except: expires=exp
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':expires,'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
def need_access(uid,cid):
    if not can_access(uid,cid): fail(403,'forbidden')
    return get_channel(cid)
def resolve_mentions(body, channel_id, author_id):
    ids=[]; import re
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',body):
        token=m.group(1)
        found=[]
        if token=='channel':
            found=[x['user_id'] for x in db().execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(channel_id,)).fetchall()]
        else:
            u=db().execute('SELECT id FROM users WHERE username=?',(token,)).fetchone()
            if u:
                w=db().execute('SELECT workspace_id FROM channels WHERE id=?',(channel_id,)).fetchone()
                if role_of(u['id'],w['workspace_id']): found=[u['id']]
        for x in found:
            if x!=author_id and x not in ids: ids.append(x)
    return ids
def read_state(uid,cid):
    import time
    for attempt in range(8):
        rc=sqlite3.connect(DB,uri=False); rc.row_factory=sqlite3.Row
        try:
            r=rc.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
            last=int(r['last_read_event_id']) if r else 0
            unread=rc.execute('SELECT COUNT(*) AS n FROM messages WHERE channel_id=? AND deleted=0 AND event_id IS NOT NULL AND event_id>?',(cid,last)).fetchone()['n']
            mention=rc.execute('SELECT COUNT(DISTINCT m.id) AS n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id IS NOT NULL AND m.event_id>? AND x.user_id=?',(cid,last,uid)).fetchone()['n']
            result={'channel_id':int(cid),'last_read_event_id':last,'unread_count':int(unread),'mention_count':int(mention)}
        finally:
            rc.close()
        if unread or attempt==7:
            return result
        time.sleep(0.02)

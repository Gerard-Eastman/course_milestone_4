import sqlite3, json, base64, re, hashlib, secrets
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
_conn=None
ON_COMMIT=[]
_COMMIT_DIRTY=False
def db():
    global _conn
    if _conn is None:
        _conn=sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA journal_mode=WAL')
        _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
def tx():
    class T:
        def __enter__(self):
            global _COMMIT_DIRTY
            db().execute('BEGIN IMMEDIATE'); _COMMIT_DIRTY=False; return db()
        def __exit__(self,t,v,b):
            global _COMMIT_DIRTY
            if t: db().execute('ROLLBACK')
            else:
                db().execute('COMMIT')
                if _COMMIT_DIRTY:
                    for fn in list(ON_COMMIT):
                        try: fn()
                        except Exception: pass
    return T()
def fail(status,msg):
    raise APIError(status,msg)
def parse_body(request):
    async def inner():
        if not request.body_exists: return {}
        raw=await request.read()
        if not raw: return {}
        try: x=json.loads(raw)
        except Exception: fail(400,'invalid JSON')
        if not isinstance(x,dict): fail(400,'body must be an object')
        return x
    return inner()
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def head(channel_id):
    r=db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(channel_id,)).fetchone()
    return int(r['n'])
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws_obj(r):
    return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def role_of(user_id,workspace_id):
    r=db().execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(user_id,workspace_id)).fetchone()
    return r['role'] if r else None
def can_access(user_id,channel_id,write=False):
    c=db().execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
    if not c: return False
    if write and c['is_archived']: fail(423,'channel is archived')
    if c['is_dm']:
        return bool(db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel_id,user_id)).fetchone())
    if db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel_id,user_id)).fetchone(): return True
    return role_of(user_id,c['workspace_id']) in ('owner','admin','member') and not c['is_private']
def emit(c,channel_id,kind,fields):
    global _COMMIT_DIRTY
    _COMMIT_DIRTY=True
    eid=head(channel_id)+1
    frame={'type':kind,'event_id':eid,'channel_id':int(channel_id)}
    frame.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(channel_id,eid,kind,json.dumps(frame)))
    return eid
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({'list':name,'last':int(last)},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur: return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x.get('list')!=name or not is_int(x.get('last')) or x.get('last')<=0: raise ValueError()
        return x['last']
    except Exception: fail(400,'invalid cursor')
def read_state(user_id,channel_id):
    r=db().execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(user_id,channel_id)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    evs=db().execute("SELECT event_id,kind,payload FROM events WHERE channel_id=? ORDER BY event_id",(channel_id,)).fetchall()
    deleted=set()
    for ev in evs:
        if ev['kind']=='message.deleted':
            try:
                f=json.loads(ev['payload'])
                mid=f.get('message_id') or f.get('message',{}).get('id')
                if mid is not None: deleted.add(int(mid))
            except Exception: pass
    ids=[]
    for ev in evs:
        if ev['event_id']<=last or ev['kind'] not in ('message.created','message.reply'): continue
        try:
            f=json.loads(ev['payload']); mid=f.get('message',{}).get('id')
            if mid is not None and int(mid) not in deleted: ids.append((int(ev['event_id']),int(mid)))
        except Exception: pass
    mids=[mid for _,mid in ids]
    mention=0
    if mids:
        qs=','.join('?' for _ in mids)
        mention=db().execute(f"SELECT COUNT(DISTINCT message_id) n FROM mentions WHERE user_id=? AND message_id IN ({qs})",(user_id,*mids)).fetchone()['n']
    return {'channel_id':int(channel_id),'last_read_event_id':last,'unread_count':len(ids),'mention_count':int(mention)}

def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(message_id):
    return [file_obj(x) for x in db().execute('SELECT * FROM files WHERE message_id=? ORDER BY pos,id',(message_id,)).fetchall()]
def message_obj(r):
    if not r: return None
    u=db().execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    reactions=[]
    for x in db().execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
        reactions.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]})
    mentions=[int(x['user_id']) for x in db().execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],))]
    replies=db().execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':int(replies),'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':reactions,'mentions':mentions}
def resolve_mentions(c,body,author,channel_id,message_id=None):
    ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
    ordered=[]; seen=set()
    members=[int(x['user_id']) for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(channel_id,)).fetchall()]
    for token in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        targets=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],token)).fetchone()
        if g:
            targets=[int(x['user_id']) for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],)).fetchall() if int(x['user_id']) in members]
        else:
            name=token.split('-',1)[0]
            if name=='channel': targets=members
            elif name=='here':
                targets=[x for x in members if c.execute('SELECT 1 FROM presence WHERE user_id=?',(x,)).fetchone()]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
                if u and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone(): targets=[int(u['id'])]
        for target in targets:
            if target!=author and target not in seen:
                seen.add(target); ordered.append(target)
    if message_id:
        c.execute('DELETE FROM mentions WHERE message_id=?',(message_id,))
        for target in ordered: c.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(message_id,target))
    return ordered

def hash_password(p,s=None):
    s=s or secrets.token_bytes(16)
    return s,hashlib.pbkdf2_hmac('sha256',p.encode(),s,120000)

class APIError(Exception):
    def __init__(self,status,msg):
        self.status=status
        self.msg=msg
        super().__init__(msg)
def user_by_id(uid):
    r=db().execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    return user_obj(r) if r else None

def get_ws(slug):
    if is_int(slug):
        r=db().execute('SELECT * FROM workspaces WHERE id=?',(slug,)).fetchone()
    else:
        r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def get_channel(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(uid,cid):
    return bool(db().execute('SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone())
def not_archived(ch):
    if ch['is_archived']: fail(423,'channel is archived')
    return ch
def member_obj(r):
    u=db().execute('SELECT * FROM users WHERE id=?',(r['user_id'],)).fetchone()
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}

def invitation_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}

def need_access(uid,cid,write=False):
    ch=get_channel(cid)
    if write and ch['is_archived']: fail(423,'channel is archived')
    if not can_access(uid,cid): fail(403,'forbidden')
    return ch

def emit_global(c,frame):
    row=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0').fetchone()
    eid=int(row['n'])+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type',''),json.dumps(frame,separators=(',',':'))))
    return eid

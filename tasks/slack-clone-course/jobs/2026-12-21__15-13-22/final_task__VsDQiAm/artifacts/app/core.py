import sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
from aiohttp import web
DB='/app/data/huddle.db'
_conn=None
def db():
    global _conn
    if _conn is None:
        _conn=sqlite3.connect(DB, isolation_level=None, check_same_thread=False)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA journal_mode=WAL')
        _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
class Tx:
    def __enter__(self):
        db().execute('BEGIN IMMEDIATE'); return db()
    def __exit__(self,typ,val,tb):
        db().execute('ROLLBACK' if typ else 'COMMIT')
def tx(): return Tx()
class APIError(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg

def fail(status,msg): raise APIError(status,msg)
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
async def parse_body(req):
    raw=await req.read()
    if not raw: return {}
    try: x=json.loads(raw.decode())
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be object')
    return x
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def user_obj(r):
    if not r:return None
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def user_by_id(uid): return db().execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
def ws_obj(r): return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
    r=db().execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def not_archived(ch):
    if ch['is_archived']: fail(423,'channel is archived')
    return ch
def can_access(uid,cid):
    r=db().execute('SELECT c.*,m.user_id cm FROM channels c LEFT JOIN channel_members m ON m.channel_id=c.id AND m.user_id=? WHERE c.id=?',(uid,cid)).fetchone()
    if not r:return False
    if r['cm'] is not None:return True
    return (not r['is_private']) and role_of(uid,r['workspace_id']) is not None
def head(cid):
    r=db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone(); return r['n']
def emit(c,cid,kind,fields):
    eid=head(cid)+1
    p={'type':kind,'event_id':eid,'channel_id':cid}; p.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(p,separators=(',',':'))))
    return p
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({'n':name,'i':int(last)}).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*(-len(cur)%4))); 
        if x.get('n')!=name or not is_int(x.get('i')): raise ValueError()
        return x['i']
    except: fail(400,'invalid cursor')
def read_state(uid,cid):
    r=db().execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}
def resolve_mentions(body,uid,cid):
    ch=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch:return []
    out=[]
    tokens=re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body)
    cm=[int(x['user_id']) for x in db().execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,)).fetchall()]
    for token in tokens:
        ids=[]
        g=db().execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],token)).fetchone()
        if g:
            ids=[int(x['user_id']) for x in db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],)).fetchall()]
        elif token.split('-',1)[0]=='channel':
            ids=cm
        elif token.split('-',1)[0]=='here':
            ids=[int(x['user_id']) for x in db().execute('SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(cid,)).fetchall()]
        else:
            name=token.split('-',1)[0]
            r=db().execute('SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE m.workspace_id=? AND u.username=?',(ch['workspace_id'],name)).fetchone()
            if r: ids=[int(r['id'])]
        for x in ids:
            if x!=uid and x not in out and (g is None and token.split('-',1)[0] not in ('channel','here') or x in cm): out.append(x)
    return out

def read_state(uid,cid):
    r=db().execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    n=db().execute('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND COALESCE(event_id,0)>?',(cid,last)).fetchone()['n']
    m=db().execute('SELECT COUNT(*) n FROM messages m WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(m.event_id,0)>? AND EXISTS (SELECT 1 FROM mentions x WHERE x.message_id=m.id AND x.user_id=?)',(cid,last,uid)).fetchone()['n']
    return {'channel_id':int(cid),'last_read_event_id':last,'unread_count':int(n),'mention_count':int(m)}

def message_obj(r):
    if not r:return None
    author=user_by_id(r['author_id'])
    replies=db().execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    ms=[int(x['user_id']) for x in db().execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()]
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(author),'body':r['body'],'parent_id':int(r['parent_id']) if r['parent_id'] is not None else None,'reply_count':int(replies),'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':reactions_of(r['id']),'mentions':ms}

def password_hash(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),salt,120000)

def invitation_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}

def get_channel(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r

def is_ch_member(uid,cid):
    return db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone() is not None

def can_access(uid,cid):
    ch=get_channel(cid)
    if is_ch_member(uid,cid): return True
    if ch['is_dm'] or ch['is_private']: return False
    return role_of(uid,ch['workspace_id']) in ('owner','admin','member')

def need_access(uid,cid):
    if not can_access(uid,cid): fail(403,'forbidden')
    return get_channel(cid)

def member_obj(r):
    u=user_obj(r)
    return {'user_id':int(r['id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':u}

def reactions_of(mid):
    rows=db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()
    out=[]
    for r in rows:
        x=next((z for z in out if z['emoji']==r['emoji']),None)
        if not x:
            x={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(x)
        x['user_ids'].append(int(r['user_id'])); x['count']+=1
    return out

def message_obj(r):
    if not r:return None
    author=user_by_id(r['author_id'])
    replies=db().execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    ms=[int(x['user_id']) for x in db().execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()]
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(author),'body':r['body'],'parent_id':int(r['parent_id']) if r['parent_id'] is not None else None,'reply_count':int(replies),'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':reactions_of(r['id']),'mentions':ms}

def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}

def files_of(mid):
    return [file_obj(r) for r in db().execute('SELECT * FROM files WHERE message_id=? ORDER BY pos,id',(mid,)).fetchall()]

def emit_global(c, frame):
    r=c.execute('SELECT COALESCE(MAX(event_id),0)+1 n FROM events WHERE channel_id=0').fetchone()
    eid=int(r['n'])
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type','user.updated'),json.dumps(frame,separators=(',',':'))))
    return frame

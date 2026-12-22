import sqlite3, os, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def db():
    c=sqlite3.connect(DB, isolation_level=None, timeout=10, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
    return c
def tx(c):
    class T:
        def __enter__(s): c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(s,t,v,b):
            c.execute('ROLLBACK' if t else 'COMMIT')
    return T()
class Failure(Exception):
    def __init__(s,status,msg): s.status=status; s.msg=msg
def fail(status,msg): raise Failure(status,msg)
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def parse_body(req):
    async def go():
        if not req.content_length: return {}
        try: x=await req.json()
        except Exception: fail(400,'invalid JSON')
        if not isinstance(x,dict): fail(400,'body must be an object')
        return x
    return go()
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return x if is_int(x) else (int(x) if isinstance(x,str) and x.isdigit() else None)
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def user_by_id(c,i): return c.execute('SELECT * FROM users WHERE id=?',(i,)).fetchone()
def ws_obj(r): return dict(r)
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def password_hash(password,salt): return hashlib.pbkdf2_hmac('sha256',password.encode(),salt,120000)
def get_ws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def get_channel(c,i):
    r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def role_of(c,wid,uid):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone()
    return r['role'] if r else None
def is_ch_member(c,cid,uid):
    return c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone() is not None
def member_obj(c,r):
    u=user_by_id(c,r['user_id'])
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def ws_obj(r):
    return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}

def not_archived(ch):
    if ch['is_archived']: fail(423,'channel is archived')
    return ch
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}
def can_access(c,uid,ch):
    if is_ch_member(c,ch['id'],uid): return True
    if ch['is_private'] or ch['is_dm']: return False
    return role_of(c,ch['workspace_id'],uid) in ('owner','admin','member')
def can_reach(c,uid,ch):
    if can_access(c,uid,ch): return True
    if ch['is_private'] or ch['is_dm']: return False
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    return w['join_mode']=='open' and role_of(c,w['id'],uid) is None
def need_access(c,uid,ch):
    if not can_access(c,uid,ch): fail(403,'forbidden')
def member_obj_user(c,r):
    return user_obj(r)
def enc_cursor(kind,last):
    raw=json.dumps({'kind':kind,'id':int(last)},separators=(',',':')).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')
def dec_cursor(value,kind):
    if value is None or value=='': return None
    try:
        pad='='*((4-len(value)%4)%4); x=json.loads(base64.urlsafe_b64decode((value+pad).encode()).decode())
        if not isinstance(x,dict) or x.get('kind')!=kind or not is_int(x.get('id')) or x['id']<=0: raise ValueError()
        return x['id']
    except Exception: fail(400,'invalid cursor')
def head(c,cid):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) AS n FROM events WHERE channel_id=?',(cid,)).fetchone()
    return int(r['n'])
def emit(c,cid,kind,fields):
    eid=head(c,cid)+1
    payload={'type':kind,'event_id':eid,'channel_id':int(cid)}
    payload.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(payload,separators=(',',':'))))
    return payload
def message_obj(c,r):
    if not r: return None
    au=user_by_id(c,r['author_id'])
    reactions=[]
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall():
        z=next((q for q in reactions if q['emoji']==x['emoji']),None)
        if not z: z={'emoji':x['emoji'],'count':0,'user_ids':[]}; reactions.append(z)
        z['count']+=1; z['user_ids'].append(int(x['user_id']))
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(au),'body':r['body'],'parent_id':int(r['parent_id']) if r['parent_id'] is not None else None,'reply_count':int(c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']),'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':reactions,'mentions':[int(x['user_id']) for x in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()]}
def resolve_mentions(c,body,ch,author):
    out=[]
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        token=m.group(1); ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],token)).fetchone()
        if g:
            ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],)).fetchall() if is_ch_member(c,ch['id'],x['user_id'])]
        else:
            base=token.split('-',1)[0]
            if base=='channel':
                ids=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(ch['id'],)).fetchall()]
            elif base=='here':
                ids=[x['user_id'] for x in c.execute('SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(ch['id'],)).fetchall()]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(base,)).fetchone()
                if u and role_of(c,ch['workspace_id'],u['id']): ids=[u['id']]
        for uid in ids:
            if int(uid)!=int(author) and int(uid) not in out: out.append(int(uid))
    return out
def read_state(c,uid,chid):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,chid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    row=c.execute('SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN EXISTS(SELECT 1 FROM mentions x WHERE x.message_id=m.id AND x.user_id=?) THEN 1 ELSE 0 END),0) mentions FROM messages m LEFT JOIN events e ON e.channel_id=m.channel_id AND e.event_id=m.event_id WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(e.event_id,m.event_id,0)>?',(uid,chid,last)).fetchone()
    return {'channel_id':int(chid),'last_read_event_id':last,'unread_count':int(row['n']),'mention_count':int(row['mentions'])}

def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(r) for r in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]

def emit_global(c,frame):
    payload=json.dumps(frame,separators=(',',':'))
    eid=head(c,0)+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type','user.updated'),payload))

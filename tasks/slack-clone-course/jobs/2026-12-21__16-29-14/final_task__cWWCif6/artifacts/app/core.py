import sqlite3, json, os, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
_conn=None
def db():
    global _conn
    if _conn is None:
        os.makedirs('/app/data',exist_ok=True)
        _conn=sqlite3.connect(DB,check_same_thread=False,isolation_level=None)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA journal_mode=WAL')
        _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
class AppError(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise AppError(status,msg)
def tx():
    class C:
        def __enter__(self):
            db().execute('BEGIN IMMEDIATE'); return db()
        def __exit__(self,t,v,b):
            db().execute('ROLLBACK' if t else 'COMMIT')
    return C()
def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def parse_body(raw):
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be an object')
    return x
def user_obj(r):
    return {k:(r[k] if r[k] is not None else '') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws_obj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode','created_at')}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'topic':r['topic'] or '',
            'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived']),
            'created_by':r['created_by'],'created_at':r['created_at']}
def role_of(uid,wid):
    r=db().execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(uid,cid,write=False):
    c=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not c: fail(404,'channel not found')
    if c['is_dm']:
        r=db().execute('SELECT 1 FROM dms WHERE channel_id=? AND (user1_id=? OR user2_id=?)',(cid,uid)).fetchone()
        if not r: fail(403,'forbidden')
    else:
        role=role_of(uid,c['workspace_id'])
        joined=db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
        if c['is_private'] and not joined: fail(403,'forbidden')
        if not role and not joined: fail(403,'forbidden')
        if write and not joined: fail(403,'forbidden')
    if write and c['is_archived']: fail(423,'channel archived')
    return c
def head(cid):
    r=db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()
    return r['n']
def emit(c,cid,kind,fields):
    eid=head(cid)+1
    frame={'type':kind,'event_id':eid,'channel_id':cid}; frame.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(frame)))
    return frame
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({'list':name,'last':last},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur: return 0
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*(-len(cur)%4)))
        if x.get('list')!=name or not is_int(x.get('last')): raise ValueError
        return x['last']
    except Exception: fail(400,'invalid cursor')
def read_state(uid,cid):
    r=db().execute('SELECT * FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    rows=db().execute('SELECT event_id FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(cid,last)).fetchall()
    mention=db().execute('SELECT COUNT(*) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND x.user_id=?',(cid,last,uid)).fetchone()['n']
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':len(rows),'mention_count':mention}
def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(mid):
    return [file_obj(x) for x in db().execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]
def message_obj(r):
    u=db().execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rr=db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()
    grouped={}
    for x in rr: grouped.setdefault(x['emoji'],[]).append(x['user_id'])
    reactions=[{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in grouped.items()]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':r['body'],
      'parent_id':r['parent_id'],'reply_count':db().execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],
      'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':reactions,
      'mentions':[x['user_id'] for x in db().execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()]}
def resolve_mentions(c,body,author,wid,cid,mid):
    seen=[]
    names=re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body)
    members=[z['user_id'] for z in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,)).fetchall()]
    for name in names:
        ids=[]
        g=c.execute('SELECT id FROM groups_tbl WHERE workspace_id=? AND handle=?',(wid,name)).fetchone()
        if g:
            ids=[z['user_id'] for z in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],)).fetchall()]
            ids=[i for i in ids if i in members]
        elif name.split('-',1)[0]=='channel':
            ids=members
        elif name.split('-',1)[0]=='here':
            try:
                ids=[z['user_id'] for z in c.execute('SELECT cm.user_id FROM channel_members cm WHERE cm.channel_id=? AND EXISTS (SELECT 1 FROM presence p WHERE p.user_id=cm.user_id) ORDER BY cm.rowid',(cid,)).fetchall()]
            except Exception:
                ids=[]
        else:
            uname=name.split('-',1)[0]
            u=c.execute('SELECT id FROM users WHERE username=?',(uname,)).fetchone()
            if u and role_of(u['id'],wid): ids=[u['id']]
        for midu in ids:
            if midu!=author and midu not in seen: seen.append(midu)
    for midu in seen: c.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(mid,midu))
def invitation_obj(r):
    exp=r['expires_at']
    if exp is not None:
        try:
            exp=datetime.fromtimestamp(float(exp),timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
        except Exception: pass
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':int(r['max_uses']),'uses':int(r['uses']),
            'expires_at':exp,'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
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
def can_access(uid,cid):
    c=get_channel(cid)
    if c['is_dm']: return is_ch_member(uid,cid)
    return is_ch_member(uid,cid) or (not c['is_private'] and role_of(uid,c['workspace_id']) in ('owner','admin','member'))
def need_access(uid,cid):
    if not can_access(uid,cid): fail(403,'forbidden')
    return get_channel(cid)
def not_archived(c):
    if c['is_archived']: fail(423,'channel archived')

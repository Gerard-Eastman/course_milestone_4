import sqlite3, os, json, hashlib, secrets, base64, datetime, re
DB='/app/data/huddle.db'
ON_COMMIT=[]
_conn=None
def db():
    global _conn
    if _conn is None:
        os.makedirs('/app/data',exist_ok=True)
        _conn=sqlite3.connect(DB,check_same_thread=False,isolation_level=None,timeout=10)
        _conn.row_factory=sqlite3.Row
        _conn.execute('PRAGMA journal_mode=WAL'); _conn.execute('PRAGMA busy_timeout=10000')
    return _conn
class Err(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Err(status,msg)
def tx():
    class C:
        def __enter__(self):
            self.c=db(); self.c.execute('BEGIN IMMEDIATE'); globals()['_emitted']=False; return self.c
        def __exit__(self,t,v,b):
            self.c.execute('ROLLBACK' if t else 'COMMIT')
            if not t and globals().get('_emitted'):
                for f in ON_COMMIT:
                    try: f()
                    except Exception: pass
    return C()
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def parse_body(request):
    async def p():
        raw=await request.read()
        if not raw:return {}
        try:
            x=json.loads(raw)
        except: fail(400,'invalid JSON')
        if not isinstance(x,dict): fail(400,'body must be object')
        return x
    return p()
def user_obj(r):
    return {k:(r[k] if r[k] is not None else '') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def ws_obj(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
    r=db().execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(uid,cid):
    r=db().execute('SELECT c.*,w.id wid FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,)).fetchone()
    if not r:return None
    if r['is_dm']:
        return db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone() is not None and r
    return (db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone() is not None or (not r['is_private'] and role_of(uid,r['wid']))) and r
def head(cid):
    r=db().execute('SELECT COALESCE(MAX(event_id),0) x FROM events WHERE channel_id=?',(cid,)).fetchone(); return r['x']
def emit(c,cid,kind,fields):
    eid=head(cid)+1
    p={'type':kind,'event_id':eid,'channel_id':cid}; p.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(p)))
    globals()['_emitted']=True
    return eid,p
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x[0]!=name or not is_int(x[1]):raise ValueError()
        return x[1]
    except: fail(400,'invalid cursor')
def read_state(uid,cid):
    r=db().execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head(cid)-last),'mention_count':0}
def resolve_mentions(body,uid,wid,cid):
    out=[]
    channel_users=[x['user_id'] for x in db().execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,)).fetchall()]
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        token=m.group(1); base=token.split('-',1)[0]
        ids=[]
        g=db().execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(wid,token)).fetchone()
        if g:
            ids=[x['user_id'] for x in db().execute('SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=? ORDER BY gm.rowid',(g['id'],cid))]
        elif base=='channel':
            ids=channel_users
        elif base=='here':
            ids=[x['user_id'] for x in db().execute('SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(cid,))]
        else:
            r=db().execute('SELECT id FROM users WHERE username=?',(base,)).fetchone()
            if r and role_of(r['id'],wid): ids=[r['id']]
        for x in ids:
            if x!=uid and x not in out:out.append(x)
    return out

def read_state(uid,cid):
    r=db().execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    rows=db().execute('SELECT m.event_id,m.id FROM messages m WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>?',(cid,last)).fetchall()
    mentions=sum(1 for x in rows if db().execute('SELECT 1 FROM mentions WHERE message_id=? AND user_id=?',(x['id'],uid)).fetchone())
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':len(rows),'mention_count':mentions}
def emit_global(c,frame):
    eid=(c.execute('SELECT COALESCE(MAX(event_id),0) x FROM events WHERE channel_id=0').fetchone()['x'] or 0)+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type'),json.dumps(frame)))
    return eid
def file_obj(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
def files_of(mid):
    return [file_obj(x) for x in db().execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]
def user_by_id(uid):
    return db().execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
def not_archived(c):
    if c['is_archived']: fail(423,'channel archived')
def get_channel(cid):
    r=db().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(uid,cid):
    return db().execute('SELECT 1 FROM channel_members WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone() is not None
def can_access(uid,cid):
    c=get_channel(cid)
    if is_ch_member(uid,cid): return True
    if c['is_private'] or c['is_dm']: return False
    return role_of(uid,c['workspace_id']) in ('owner','admin','member')
def need_access(uid,cid):
    if not can_access(uid,cid): fail(403,'forbidden')
def message_obj(r):
    if not r:return None
    a=user_by_id(r['author_id'])
    reacts=[]
    for x in db().execute('SELECT emoji,MIN(rowid) first FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY first',(r['id'],)):
        ids=[z['user_id'] for z in db().execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(r['id'],x['emoji']))]
        reacts.append({'emoji':x['emoji'],'count':len(ids),'user_ids':ids})
    mids=[x['user_id'] for x in db().execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],))]
    count=db().execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':count,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':reacts,'mentions':mids}
def member_obj(r):
    u=user_obj(user_by_id(r['user_id']))
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':u}
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}

import sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def db():
    c=sqlite3.connect(DB, isolation_level=None, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
    return c
def init():
    c=db()
    with open('/app/schema.sql') as f: c.executescript(f.read())
    c.close()
def tx(c):
    class T:
        def __enter__(self):
            c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(self,typ,val,tb):
            c.execute('ROLLBACK' if typ else 'COMMIT')
    return T()
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def parse_body(req):
    async def p():
        if not req.body_exists: return {}
        try: x=await req.json()
        except Exception: fail(400,'invalid JSON')
        if not isinstance(x,dict): fail(400,'body must be object')
        return x
    return p()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def user_obj(r):
    return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws_obj(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode'],'created_at':r['created_at']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':int(r['workspace_id'] if r['workspace_id'] is not None else 0),'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(c,wid,uid):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone()
    return r['role'] if r else None
def can_access(c,ch,uid):
    if not ch:return False
    if ch['is_dm']:
        return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone())
    if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone():
        return True
    if ch['is_private']:
        return False
    return role_of(c,ch['workspace_id'],uid) in ('owner','admin','member')
def head(c,cid):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone(); return r['n']
def emit(c,cid,kind,fields):
    eid=head(c,cid)+1
    p={'type':kind,'event_id':eid,'channel_id':cid}; p.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(p)))
    return eid
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        s=cur+'='*((4-len(cur)%4)%4); x=json.loads(base64.urlsafe_b64decode(s))
        if x[0]!=name or not is_int(x[1]): raise ValueError()
        return x[1]
    except Exception: fail(400,'invalid cursor')
def read_state(c,uid,cid):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    unread=c.execute('SELECT count(*) n FROM messages WHERE channel_id=? AND deleted=0 AND COALESCE(event_id,id)>?',(cid,last)).fetchone()['n']
    mention=c.execute('SELECT count(*) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(m.event_id,m.id)>? AND x.user_id=?',(cid,last,uid)).fetchone()['n']
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mention}
def user_by_id(c,uid): return c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
def file_obj(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(r) for r in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,))]
def message_obj(c,r):
    a=user_by_id(c,r['author_id'])
    rx=[]
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)):
        z=next((q for q in rx if q['emoji']==x['emoji']),None)
        if z:z['user_ids'].append(x['user_id']); z['count']+=1
        else:rx.append({'emoji':x['emoji'],'count':1,'user_ids':[x['user_id']]})
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':rx,'mentions':[x['user_id'] for x in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],))]}
def resolve_mentions(c,cid,body,author,wid):
    out=[]; ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(wid,name)).fetchone()
        if g: ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],))]
        elif name.split('-')[0]=='channel':
            ids=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,))]
        elif name.split('-')[0]=='here':
            ids=[x['user_id'] for x in c.execute('SELECT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(cid,))]
        else:
            u=c.execute('SELECT id FROM users WHERE username=?',(name.split('-')[0],)).fetchone()
            if u and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,u['id'])).fetchone(): ids=[u['id']]
        for uid in ids:
            if int(uid)!=int(author) and uid not in out: out.append(uid)
    return [uid for uid in out if int(uid)!=int(author)]

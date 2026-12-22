import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
ON_COMMIT=[]
_COMMITTED=False
def db():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB_PATH, isolation_level=None, timeout=10, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
    return c
def tx(c):
    class T:
        def __enter__(s):
            global _COMMITTED
            _COMMITTED=False; c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(s,t,v,b):
            global _COMMITTED
            c.execute('ROLLBACK' if t else 'COMMIT')
            if not t and _COMMITTED:
                for f in ON_COMMIT:
                    try: f()
                    except Exception: pass
    return T()
def fail(status,msg):
    e=Exception(msg); e.status=status; return e
def parse_body(raw):
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: raise fail(400,'invalid JSON')
    if not isinstance(x,dict): raise fail(400,'object required')
    return x
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x):
    try:
        if isinstance(x,bool) or (isinstance(x,str) and (not x.strip() or not x.strip().isdigit())): return None
        n=int(x)
        return n if n>0 else None
    except: return None
def head(c,ch):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone(); return r['n']
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws_obj(r):
    return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(c,uid,wid):
    r=c.execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(c,uid,ch,write=False):
    r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
    if not r: raise fail(404,'channel not found')
    if write and r['is_archived']: raise fail(423,'channel archived')
    if r['is_dm']:
        ok=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone()
    else:
        role=role_of(c,uid,r['workspace_id'])
        ok=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,uid)).fetchone() or (not r['is_private'] and role in ('owner','admin','member'))
    if not ok: raise fail(403,'forbidden')
    return r
def can_reach(c,ch,uid):
    role=role_of(c,uid,ch['workspace_id'])
    member=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
    if ch['is_dm'] or ch['is_private']: return bool(member)
    return bool(member or role in ('owner','admin','member') or (not role and c.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch['workspace_id'],)).fetchone()['join_mode']=='open'))
def can_read_file(c,r,uid):
    if r['uploader_id']==uid:return True
    if r['message_id'] is None:return False
    m=c.execute('SELECT * FROM messages WHERE id=?',(r['message_id'],)).fetchone()
    return bool(m and not m['deleted'] and can_access(c,uid,m['channel_id']))
def scrub_events(c,m):
    for e in c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=? AND kind IN ('message.created','message.reply','message.updated')",(m['channel_id'],m['event_id'] or 0)).fetchall():
        try:
            f=json.loads(e['payload'])
            if f.get('message',{}).get('id')==m['id']:
                f['message']['body']=''; f['message']['files']=[]
                c.execute('UPDATE events SET payload=? WHERE seq=?',(json.dumps(f),e['seq']))
        except Exception: pass
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps([name,int(last)]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        s=cur+'='*((4-len(cur)%4)%4); x=json.loads(base64.urlsafe_b64decode(s)); 
        if x[0]!=name: raise ValueError()
        return int(x[1])
    except: raise fail(400,'invalid cursor')
def read_state(c,uid,ch):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,ch)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    unread=c.execute("SELECT COUNT(*) n FROM events e JOIN messages m ON m.channel_id=e.channel_id AND m.event_id=e.event_id WHERE e.channel_id=? AND m.deleted=0 AND e.kind IN ('message.created','message.reply') AND (e.event_id>? OR (e.event_id=? AND e.event_id < (SELECT MAX(event_id) FROM events WHERE channel_id=?) AND m.parent_id IS NOT NULL))",(ch,last,last,ch)).fetchone()['n']
    mentions=c.execute('SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND COALESCE(m.event_id,0)>? AND x.user_id=?',(ch,last,uid)).fetchone()['n']
    return {'channel_id':int(ch),'last_read_event_id':last,'unread_count':int(unread),'mention_count':int(mentions)}
def resolve_mentions(c,body,author,ch):
    cr=c.execute('SELECT workspace_id FROM channels WHERE id=?',(ch,)).fetchone()
    if not cr:return []
    wid=cr['workspace_id']; author=int(author); ids=[]
    tokens=re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body or '')
    for token in tokens:
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(wid,token)).fetchone()
        if g:
            targets=[x['user_id'] for x in c.execute('SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=? AND gm.user_id<>? ORDER BY gm.rowid',(g['id'],ch,author))]
        else:
            name=token.split('-',1)[0]
            if name=='channel':
                targets=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(ch,))]
            elif name=='here':
                targets=[x['user_id'] for x in c.execute('SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(ch,))]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
                targets=[u['id']] if u and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,u['id'])).fetchone() else []
        for i in targets:
            i=int(i)
            if i!=int(author) and i not in ids: ids.append(i)
    return [i for i in ids if int(i)!=int(author) and int(i) in {x['id'] for x in c.execute('SELECT id FROM users')}]

def message_obj(c,r):
    if not r:return None
    u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    reactions=[]
    for x in c.execute('SELECT emoji FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(r['id'],)):
        users=[int(z['user_id']) for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(r['id'],x['emoji']))]
        reactions.append({'emoji':x['emoji'],'count':len(users),'user_ids':users})
    rc=c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    mentions=[x['user_id'] for x in c.execute('SELECT user_id FROM mentions WHERE message_id=? AND CAST(user_id AS INTEGER)<>CAST(? AS INTEGER) ORDER BY rowid',(r['id'],int(r['author_id'])))]
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(u),'body':'' if r['deleted'] else r['body'],'parent_id':r['parent_id'],'reply_count':rc,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':reactions,'mentions':mentions}
def emit(c,ch,kind,fields):
    global _COMMITTED
    _COMMITTED=True
    eid=head(c,ch)+1
    p={'type':kind,'event_id':eid,'channel_id':int(ch)}; p.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(ch,eid,kind,json.dumps(p)))
    return eid,p
def hash_password(password,salt=None):
    salt=salt or secrets.token_bytes(16)
    return salt,hashlib.pbkdf2_hmac('sha256',password.encode(),salt,120000)

def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(r) for r in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]

import os, sqlite3, json, base64, hashlib, hmac, secrets, re
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
ON_COMMIT=[]
_COMMITTED=False
def db():
    c=sqlite3.connect(DB_PATH, timeout=10, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    c.execute('PRAGMA journal_mode=WAL')
    return c
def tx(c):
    class T:
        def __enter__(self):
            global _COMMITTED
            _COMMITTED=False
            c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(self,t,v,b):
            global _COMMITTED
            if t: c.execute('ROLLBACK')
            else:
                c.execute('COMMIT')
                if _COMMITTED:
                    for f in list(ON_COMMIT):
                        try: f()
                        except Exception: pass
    return T()
class Fail(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Fail(status,msg)
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(v): return isinstance(v,int) and not isinstance(v,bool)
def as_id(v):
    if is_int(v): return v
    if isinstance(v,str) and v.isdigit(): return int(v)
    return None
async def parse_body(req):
    raw=await req.read()
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be an object')
    return x
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({'l':name,'v':last},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur: return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x.get('l')!=name or not is_int(x.get('v')): raise ValueError()
        return x['v']
    except Exception: fail(400,'invalid cursor')
def user_obj(r):
    return {k:(r[k] if r[k] is not None else '') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws_obj(r):
    return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def role_of(c,wid,uid):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone()
    return r['role'] if r else None
def can_access(c,ch,uid):
    if not ch: return False
    if ch['is_dm']: return is_ch_member(c,ch['id'],uid)
    if is_ch_member(c,ch['id'],uid): return True
    return not ch['is_private'] and role_of(c,ch['workspace_id'],uid) in ('owner','admin','member')
def need_access(c,ch,uid):
    if not can_access(c,ch,uid): fail(403,'forbidden')

def head(c,cid):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()
    return r['n']
def emit(c,cid,kind,fields):
    eid=head(c,cid)+1
    frame={'type':kind,'event_id':eid,'channel_id':cid}; frame.update(fields)
    global _COMMITTED
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(frame)))
    _COMMITTED=True
    return eid,frame
def read_state(c,uid,cid):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    rows=c.execute('SELECT m.id FROM messages m JOIN events e ON e.channel_id=m.channel_id AND e.event_id=m.event_id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND e.kind IN (\'message.created\',\'message.reply\')',(cid,last)).fetchall()
    unread=len(rows)
    mids=[x['id'] for x in rows]
    mention=0
    if mids:
        marks=','.join('?' for _ in mids)
        mention=c.execute('SELECT COUNT(DISTINCT message_id) n FROM mentions WHERE user_id=? AND message_id IN ('+marks+')',[uid]+mids).fetchone()['n']
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mention}
def message_obj(c,r):
    if not r: return None
    u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rr=c.execute('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':'' if r['deleted'] else r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'event_id':r['event_id'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':[{'emoji':x['emoji'],'count':x['count'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rr],'mentions':[x['user_id'] for x in c.execute('SELECT user_id FROM mentions WHERE message_id=?',(r['id'],))]}
def resolve_mentions(c,body,cid,author):
    ch=c.execute('SELECT workspace_id FROM channels WHERE id=?',(cid,)).fetchone()
    out=[]
    for m in re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',body):
        for u in c.execute('SELECT id FROM users WHERE username=?',(m,)):
            if u['id']!=author and can_access(c,c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(),u['id']): out.append(u['id'])
    return list(dict.fromkeys(out))
def auth_token(c,token):
    if not token: return None
    r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
    return r
def hashpw(p,s=None):
    s=s or secrets.token_bytes(16); return s,hashlib.pbkdf2_hmac('sha256',p.encode(),s,150000)
def user_by_id(c,uid):
    r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    if not r: fail(404,'unknown user')
    return r
def get_ws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'unknown workspace')
    return r
def get_channel(c,cid):
    r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: fail(404,'unknown channel')
    return r
def not_archived(ch):
    if ch['is_archived']: fail(423,'channel is archived')
def is_ch_member(c,cid,uid):
    return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone())
def member_obj(c,r):
    u=c.execute('SELECT * FROM users WHERE id=?',(r['user_id'],)).fetchone()
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}

def resolve_mentions(c,body,cid,author):
    ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch: return []
    wsid=ch['workspace_id']; out=[]
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',body):
        name=m.group(1)
        ids=[]
        if name=='channel':
            ids=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,)).fetchall()]
        else:
            x=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
            if x and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wsid,x['id'])).fetchone(): ids=[x['id']]
        for uid in ids:
            if uid!=author and uid not in out: out.append(uid)
    return out
def file_obj(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(x) for x in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]
def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type','user.updated'),json.dumps(frame)))
    return eid,frame
def can_reach(c,ch,uid):
    if can_access(c,ch,uid): return True
    if ch and not ch['is_private'] and not ch['is_dm']:
        w=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        return bool(w and w['join_mode']=='open' and role_of(c,ch['workspace_id'],uid) is None)
    return False
def can_read_file(c,f,uid):
    if f['uploader_id']==uid: return True
    if f['message_id'] is None: return False
    m=c.execute('SELECT * FROM messages WHERE id=?',(f['message_id'],)).fetchone()
    if not m or m['deleted']: return False
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    return bool(ch and can_access(c,ch,uid))
def scrub_events(c,m):
    rows=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=? AND kind IN ('message.created','message.reply','message.updated')",(m['channel_id'],m['event_id'] or 0)).fetchall()
    for row in rows:
        try:
            frame=json.loads(row['payload'])
            if isinstance(frame.get('message'),dict) and frame['message'].get('id')==m['id']:
                frame['message']['body']=''; frame['message']['files']=[]
                c.execute('UPDATE events SET payload=? WHERE seq=?',(json.dumps(frame),row['seq']))
        except Exception: pass
def auth_token(c,token):
    if not token: return None
    return c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()

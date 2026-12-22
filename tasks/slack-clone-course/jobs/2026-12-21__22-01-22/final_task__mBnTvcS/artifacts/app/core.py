import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
from aiohttp import web

DB_PATH='/app/data/huddle.db'
ON_COMMIT=[]
_EMITTED=False

def db():
    os.makedirs('/app/data', exist_ok=True)
    c=sqlite3.connect(DB_PATH, isolation_level=None, timeout=10, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
    return c

def tx(c):
    class Ctx:
        def __enter__(self):
            global _EMITTED
            _EMITTED=False
            c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(self,typ,val,tb):
            global _EMITTED
            if typ:
                c.execute('ROLLBACK'); _EMITTED=False
            else:
                c.execute('COMMIT')
                if _EMITTED:
                    for fn in list(ON_COMMIT):
                        try: fn()
                        except Exception: pass
                _EMITTED=False
    return Ctx()

def fail(status,msg):
    raise web.HTTPException(reason=msg) if False else ApiError(status,msg)

class ApiError(Exception):
    def __init__(self,status,msg):
        self.status=status; self.msg=msg
        super().__init__(msg)

def parse_body(request):
    async def get():
        if not request.content_length:
            return {}
        try: x=await request.json()
        except Exception: raise ApiError(400,'invalid JSON')
        if not isinstance(x,dict): raise ApiError(400,'body must be an object')
        return x
    return get()

def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')

def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return x if is_int(x) and x>0 else (int(x) if isinstance(x,str) and x.isdigit() and int(x)>0 else None)

def user_obj(r):
    if not r: return None
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}

def ws_obj(r):
    return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}

def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'topic':r['topic'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}

def role_of(c,uid,wid):
    r=c.execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None

def can_access(c,uid,ch):
    if not ch: return False
    if ch['is_dm']:
        return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone())
    member=bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone())
    if member: return True
    role=role_of(c,uid,ch['workspace_id'])
    if ch['is_private']: return False
    return role in ('owner','admin','member')

def head(c,cid):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) x FROM events WHERE channel_id=?',(cid,)).fetchone()
    return int(r['x'])

def enc_cursor(name,last):
    raw=json.dumps({'l':name,'i':int(last)},separators=(',',':')).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')

def dec_cursor(cur,name):
    if not cur: return None
    try:
        raw=base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)); x=json.loads(raw)
        if x.get('l')!=name or not is_int(x.get('i')): raise ValueError()
        return x['i']
    except Exception: raise ApiError(400,'invalid cursor')

def read_state(c,uid,cid):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    unread=c.execute('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(cid,last)).fetchone()['n']
    mentions=c.execute('SELECT COUNT(*) n FROM mentions mn JOIN messages m ON m.id=mn.message_id WHERE mn.user_id=? AND m.channel_id=? AND m.deleted=0 AND m.event_id>?',(uid,cid,last)).fetchone()['n']
    return {'channel_id':int(cid),'last_read_event_id':last,'unread_count':int(unread),'mention_count':int(mentions)}

def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}

def files_of(c,mid):
    return [file_obj(x) for x in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]

def message_obj(c,r):
    if not r: return None
    author=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    reactions=[]
    by_emoji={}
    for q in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)):
        if q['emoji'] not in by_emoji:
            by_emoji[q['emoji']]={'emoji':q['emoji'],'count':0,'user_ids':[]}
            reactions.append(by_emoji[q['emoji']])
        by_emoji[q['emoji']]['user_ids'].append(int(q['user_id']))
        by_emoji[q['emoji']]['count']+=1
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(author),'body':'' if r['deleted'] else r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':reactions,'mentions':[int(x['user_id']) for x in c.execute('SELECT user_id FROM mentions WHERE message_id=?',(r['id'],))]}

def user_by_id(c,uid): return c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()

def token_user(c,t):
    r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone()
    return r

def hashpw(password,salt):
    return hashlib.pbkdf2_hmac('sha256',password.encode(),salt,120000)

def new_token():
    return secrets.token_urlsafe(32)

def emit(c,cid,kind,fields):
    global _EMITTED
    _EMITTED=True
    eid=head(c,cid)+1
    payload={'type':kind,'event_id':eid,'channel_id':int(cid)}
    payload.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(payload,separators=(',',':'))))
    return eid,payload

def resolve_mentions(c,body,author,cid):
    out=[]
    ch=c.execute('SELECT workspace_id FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch: return out
    for token in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],token)).fetchone()
        if g:
            ids=[int(x['user_id']) for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],)) if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,x['user_id'])).fetchone()]
        else:
            name=token.split('-',1)[0]
            if name=='channel':
                ids=[int(x['user_id']) for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,))]
            elif name=='here':
                ids=[int(x['user_id']) for x in c.execute('SELECT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(cid,))]
            else:
                x=c.execute('SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE u.username=? AND m.workspace_id=?',(name,ch['workspace_id'])).fetchone()
                if x: ids=[int(x['id'])]
        for uid in ids:
            if uid!=author and uid not in out: out.append(uid)
    return out

def emit_global(c,frame):
    eid=head(c,0)+1
    payload=dict(frame)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,payload.get('type','user.updated'),json.dumps(payload,separators=(',',':'))))
    return eid,payload

def can_reach(c,ch,uid):
    if can_access(c,uid,ch): return True
    if ch['is_private'] or ch['is_dm']: return False
    w=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    return bool(w and w['join_mode']=='open' and role_of(c,uid,ch['workspace_id']) is None)

def can_read_file(c,f,uid):
    if int(f['uploader_id'])==uid: return True
    if f['message_id'] is None: return False
    m=c.execute('SELECT * FROM messages WHERE id=?',(f['message_id'],)).fetchone()
    if not m or m['deleted']: return False
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    return bool(ch and can_access(c,uid,ch))

def scrub_events(c,m):
    rows=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=? AND kind IN ('message.created','message.reply','message.updated')",(m['channel_id'],m['event_id'] or 0)).fetchall()
    for row in rows:
        frame=json.loads(row['payload'])
        msg=frame.get('message')
        if isinstance(msg,dict) and msg.get('id')==int(m['id']):
            msg['body']=''
            msg['files']=[]
            c.execute('UPDATE events SET payload=? WHERE seq=?',(json.dumps(frame,separators=(',',':')),row['seq']))

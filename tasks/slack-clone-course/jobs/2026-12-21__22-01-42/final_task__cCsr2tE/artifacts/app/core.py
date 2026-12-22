import sqlite3, json, os, hashlib, secrets, base64, re
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
ON_COMMIT=[]
_EMITTING=False
def db():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=10000')
    return c
class Tx:
    def __init__(self,c): self.c=c
    def __enter__(self):
        global _EMITTING
        _EMITTING=False
        self.c.execute('BEGIN IMMEDIATE'); return self.c
    def __exit__(self,t,v,b):
        global _EMITTING
        self.c.execute('ROLLBACK' if t else 'COMMIT')
        if not t and _EMITTING:
            for f in list(ON_COMMIT):
                try: f()
                except Exception: pass
def tx(c): return Tx(c)
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
async def parse_body(req):
    raw=await req.read()
    if not raw: return {}
    try: x=json.loads(raw.decode())
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be object')
    return x
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x):
    if is_int(x): return x
    if isinstance(x,str) and x.isdigit(): return int(x)
    return None
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def user_by_id(c,i): return c.execute('select * from users where id=?',(i,)).fetchone()
def ws_obj(r): return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(c,w,u):
    r=c.execute('select role from members where workspace_id=? and user_id=?',(w,u)).fetchone()
    return r['role'] if r else None
def can_access(c,ch,u,write=False):
    if not ch: return False
    if ch['is_dm']: return c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u)).fetchone() is not None
    if c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u)).fetchone(): return True
    role=role_of(c,ch['workspace_id'],u)
    if role not in ('owner','admin','member'): return False
    if ch['is_private']: return False
    return True
def password(p,s=None):
    s=s or secrets.token_bytes(16)
    return s,hashlib.pbkdf2_hmac('sha256',p.encode(),s,120000)
def token(): return secrets.token_urlsafe(32)
def head(c,ch):
    r=c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(ch,)).fetchone(); return r['n']
def emit(c,ch,kind,fields):
    eid=head(c,ch)+1; frame={'type':kind,'event_id':eid,'channel_id':ch}; frame.update(fields)
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(ch,eid,kind,json.dumps(frame,separators=(',',':'))))
    global _EMITTING
    _EMITTING=True
    return eid,frame
def message_obj(c,r):
    a=user_by_id(c,r['author_id'])
    reactions=[]
    seen=[]
    for z in c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(r['id'],)):
        if z['emoji'] not in seen: seen.append(z['emoji'])
    for emoji in seen:
        ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(r['id'],emoji))]
        reactions.append({'emoji':emoji,'count':len(ids),'user_ids':ids})
    replies=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
    mids=[x['user_id'] for x in c.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],))]
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':reactions,'mentions':mids}
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x[0]!=name or not is_int(x[1]): raise ValueError()
        return x[1]
    except: fail(400,'invalid cursor')
def get_ws(c,slug):
    r=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def get_channel(c,i):
    r=c.execute('select * from channels where id=?',(i,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(c,ch,u):
    cid=ch['id'] if hasattr(ch,'keys') else ch
    return c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,u)).fetchone() is not None
def member_obj(c,r):
    u=user_by_id(c,r['user_id'])
    return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}

def not_archived(ch):
    if ch['is_archived']: fail(423,'channel is archived')
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}
def need_access(c,ch,u):
    if not can_access(c,ch,u): fail(403,'forbidden')
def resolve_mentions(c,body,ch,u):
    import re
    row=ch if hasattr(ch,'keys') else c.execute('select * from channels where id=?',(ch,)).fetchone()
    cid=row['id']; wid=row['workspace_id']; ids=[]
    for tok in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        base=tok.split('-',1)[0]; found=[]
        g=c.execute('select * from groups where workspace_id=? and handle=?',(wid,tok)).fetchone()
        if g: found=[x['user_id'] for x in c.execute('select user_id from group_members where group_id=? order by rowid',(g['id'],)) if c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,x['user_id'])).fetchone()]
        elif base=='channel': found=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,))]
        elif base=='here': found=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,)) if c.execute('select 1 from presence where user_id=?',(x['user_id'],)).fetchone()]
        else:
            z=c.execute('select id from users where username=?',(base,)).fetchone()
            if z and c.execute('select 1 from members where workspace_id=? and user_id=?',(wid,z['id'])).fetchone():found=[z['id']]
        for i in found:
            if i!=u and i not in ids:ids.append(i)
    return ids
def read_state(c,ch,u):
    x=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(u,ch)).fetchone()
    last=int(x['last_read_event_id']) if x else 0
    unread=c.execute('select count(*) n from messages where channel_id=? and deleted=0 and event_id>?',(ch,last)).fetchone()['n']
    mentions=c.execute('select count(distinct m.id) n from messages m join mentions n on n.message_id=m.id where m.channel_id=? and m.deleted=0 and m.event_id>? and n.user_id=?',(ch,last,u)).fetchone()['n']
    return {'channel_id':int(ch),'last_read_event_id':last,'unread_count':int(unread),'mention_count':int(mentions)}
def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(x) for x in c.execute('select * from files where message_id=? order by pos',(mid,)).fetchall()]
def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(0,eid,frame['type'],json.dumps(frame,separators=(',',':'))))
    global _EMITTING
    _EMITTING=True
    return eid,frame
def can_reach(c,ch,u):
    if can_access(c,ch,u): return True
    if ch['is_dm'] or ch['is_private']: return False
    w=c.execute('select join_mode from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    return bool(w and w['join_mode']=='open' and role_of(c,ch['workspace_id'],u) is None)
def can_read_file(c,f,u):
    if f['uploader_id']==u: return True
    if f['message_id'] is None: return False
    m=c.execute('select * from messages where id=?',(f['message_id'],)).fetchone()
    if not m or m['deleted']: return False
    ch=c.execute('select * from channels where id=?',(m['channel_id'],)).fetchone()
    return bool(ch and can_access(c,ch,u))
def scrub_events(c,m):
    rows=c.execute('select seq,payload,kind from events where channel_id=? and event_id>=? and kind in (?,?,?)',(m['channel_id'],m['event_id'],'message.created','message.reply','message.updated')).fetchall()
    for r in rows:
        frame=json.loads(r['payload'])
        if frame.get('message',{}).get('id')==m['id']:
            frame['message']['body']=''
            frame['message']['files']=[]
            c.execute('update events set payload=? where seq=?',(json.dumps(frame,separators=(',',':')),r['seq']))

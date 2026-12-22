import sqlite3, os, json, base64, datetime, secrets, hashlib, re
from aiohttp import web

DB_PATH='/app/data/huddle.db'
os.makedirs('/app/data', exist_ok=True)
db=sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
db.row_factory=sqlite3.Row
db.execute('PRAGMA journal_mode=WAL')
db.execute('PRAGMA busy_timeout=10000')

def tx():
    class C:
        def __enter__(self):
            db.execute('BEGIN IMMEDIATE'); return db
        def __exit__(self,t,v,b):
            db.execute('ROLLBACK' if t else 'COMMIT')
    return C()

def fail(status,msg):
    raise web.HTTPException(reason=msg) if False else ApiError(status,msg)

class ApiError(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')

def parse_body(req):
    if not req.can_read_body: return {}
    try: x=json.loads((yield_body:=None) or '{}')
    except Exception: raise ApiError(400,'invalid JSON')
    return x if isinstance(x,dict) else (_ for _ in ()).throw(ApiError(400,'body must be object'))

async def body(req):
    raw=await req.read()
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: raise ApiError(400,'invalid JSON')
    if not isinstance(x,dict): raise ApiError(400,'body must be object')
    return x

def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(s,name):
    if not s: return None
    try:
        x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4)))
        if x[0]!=name or not is_int(x[1]): raise ValueError()
        return x[1]
    except Exception: raise ApiError(400,'invalid cursor')

def user_obj(r):
    return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws_obj(r):
    return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'topic':r['topic'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
    r=db.execute('select role from members where user_id=? and workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(uid,cid):
    c=db.execute('select * from channels where id=?',(cid,)).fetchone()
    if not c: return None
    if c['is_dm']:
        return bool(db.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone())
    return bool(db.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone()) or (not c['is_private'] and role_of(uid,c['workspace_id']) is not None)
def head(cid):
    r=db.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()
    return r['n']
def emit(cid,kind,fields):
    eid=head(cid)+1
    frame={'type':kind,'event_id':eid,'channel_id':cid,**fields}
    db.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(frame)))
    return eid,frame
def read_state(uid,cid):
    r=db.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head(cid)-last),'mention_count':0}
def resolve_mentions(bodytext,uid,wid,cid):
    out=[]
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',bodytext):
        r=db.execute('select id from users where username=?',(name,)).fetchone()
        if r and r['id']!=uid and (role_of(r['id'],wid) is not None) and can_access(r['id'],cid) and r['id'] not in out: out.append(r['id'])
    return out

def user_by_id(uid):
    return db.execute('select * from users where id=?',(uid,)).fetchone()

def get_ws(slug):
    r=db.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not r: raise ApiError(404,'workspace not found')
    return r

def get_channel(cid):
    r=db.execute('select * from channels where id=?',(cid,)).fetchone()
    if not r: raise ApiError(404,'channel not found')
    return r

def is_ch_member(uid,cid):
    return bool(db.execute('select 1 from channel_members where user_id=? and channel_id=?',(uid,cid)).fetchone())

def member_obj(r):
    u=user_by_id(r['user_id']); o=user_obj(u)
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':o}

def invitation_obj(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}

def can_access(uid,cid):
    c=get_channel(cid)
    if is_ch_member(uid,cid): return True
    return (not c['is_private'] and not c['is_dm'] and role_of(uid,c['workspace_id']) in ('owner','admin','member'))

def need_access(uid,cid):
    if not can_access(uid,cid): raise ApiError(403,'forbidden')

def not_archived(cid):
    if get_channel(cid)['is_archived']: raise ApiError(423,'channel archived')

def message_obj(r):
    author=user_by_id(r['author_id'])
    reactions=[]
    for x in db.execute('select emoji,user_id from reactions where message_id=? order by rowid',(r['id'],)):
        z=next((q for q in reactions if q['emoji']==x['emoji']),None)
        if z is None:
            z={'emoji':x['emoji'],'count':0,'user_ids':[]}; reactions.append(z)
        z['count']+=1; z['user_ids'].append(x['user_id'])
    files=[]
    try:
        fs=db.execute('select f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at from files f join message_files mf on mf.file_id=f.id where mf.message_id=? order by mf.pos',(r['id'],)).fetchall()
    except sqlite3.OperationalError:
        fs=[]
    for f in fs:
        files.append(dict(f))
    mentions=[x['user_id'] for x in db.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],))]
    replies=db.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(author),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':reactions,'mentions':mentions}

def resolve_mentions(text, author_id, workspace_id, channel_id):
    out=[]
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])', text):
        ids=[]
        g=db.execute('select id from groups_tbl where workspace_id=? and handle=?',(workspace_id,name)).fetchone()
        if g:
            ids=[x['user_id'] for x in db.execute('select user_id from group_members where group_id=? order by rowid',(g['id'],))
                 if is_ch_member(x['user_id'],channel_id)]
        else:
            base=name.split('-',1)[0]
            if base=='channel':
                ids=[x['user_id'] for x in db.execute('select user_id from channel_members where channel_id=? order by rowid',(channel_id,))]
            elif base=='here':
                ids=[x['user_id'] for x in db.execute('select distinct cm.user_id from channel_members cm join presence p on p.user_id=cm.user_id where cm.channel_id=?',(channel_id,))]
            else:
                u=db.execute('select id from users where username=?',(base,)).fetchone()
                if u: ids=[u['id']]
        for x in ids:
            if x != author_id and db.execute('select 1 from members where workspace_id=? and user_id=?',(workspace_id,x)).fetchone() and x not in out:
                out.append(x)
    return out

def read_state(uid, cid):
    r=db.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    rows=db.execute('select id,event_id from messages where channel_id=? and deleted=0 and event_id>? order by event_id',(cid,last)).fetchall()
    mention=sum(1 for x in rows if db.execute('select 1 from mentions where message_id=? and user_id=?',(x['id'],uid)).fetchone())
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':len(rows),'mention_count':mention}

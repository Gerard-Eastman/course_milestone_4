import os, sqlite3, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def db():
    c=sqlite3.connect(DB, timeout=10, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    c.execute('PRAGMA journal_mode=WAL')
    return c
def tx(c):
    class T:
        def __enter__(self):
            c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(self,t,v,b):
            c.execute('ROLLBACK' if t else 'COMMIT')
    return T()
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def parse_body(data):
    if not data:return {}
    try: x=json.loads(data)
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be an object')
    return x
def user_obj(r):
    return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws_obj(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(c,wid,uid):
    r=c.execute('select role from members where workspace_id=? and user_id=?',(wid,uid)).fetchone()
    return r['role'] if r else None
def can_access(c,ch,uid):
    if not ch:return False
    if ch['is_dm']: return bool(c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],uid)).fetchone())
    if ch['is_private']: return bool(c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],uid)).fetchone())
    return role_of(c,ch['workspace_id'],uid) is not None
def head(c,cid):
    r=c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone(); return r['n']
def emit(c,cid,kind,fields):
    eid=head(c,cid)+1
    p={'type':kind,'event_id':eid,'channel_id':cid}; p.update(fields)
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(p)))
    return eid,p
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps({'l':last,'n':name},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return 0
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x.get('n')!=name or not is_int(x.get('l')): raise ValueError()
        return x['l']
    except Exception: fail(400,'invalid cursor')
def read_state(c,uid,cid):
    r=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    rows=c.execute('select id from messages where channel_id=? and deleted=0 and event_id>?',(cid,last)).fetchall()
    mentions=sum(1 for x in rows if c.execute('select 1 from mentions where message_id=? and user_id=?',(x['id'],uid)).fetchone())
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':len(rows),'mention_count':mentions}

def resolve_mentions(c,body,author,cid,wid):
    out=[]
    for n in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',body):
        ids=[]
        if n=='channel':
            ids=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,)).fetchall()]
        else:
            r=c.execute('select id from users where username=?',(n,)).fetchone()
            if r and role_of(c,wid,r['id']) is not None: ids=[r['id']]
        for uid in ids:
            if uid!=author and uid not in out: out.append(uid)
    return out

def message_obj(c,r):
    if not r:return None
    author=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    reactions=[]
    emrows=c.execute('select emoji,min(rowid) first_row from reactions where message_id=? group by emoji order by first_row',(r['id'],)).fetchall()
    for x in emrows:
        ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(r['id'],x['emoji']))]
        reactions.append({'emoji':x['emoji'],'count':len(ids),'user_ids':ids})
    replies=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
    mids=[x['user_id'] for x in c.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],))]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(author),'body':'' if r['deleted'] else r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':reactions,'mentions':mids}
def user_by_id(c,uid):
    return c.execute('select * from users where id=?',(uid,)).fetchone()
def not_archived(ch):
    if ch['is_archived']: fail(423,'channel is archived')
def member_obj(c,r):
    u=user_by_id(c,r['user_id'])
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
def is_ch_member(c,cid,uid):
    return bool(c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone())
def can_access(c,ch,uid):
    if not ch:return False
    if ch['is_dm']: return is_ch_member(c,ch['id'],uid)
    if is_ch_member(c,ch['id'],uid): return True
    return not ch['is_private'] and role_of(c,ch['workspace_id'],uid) in ('owner','admin','member')
def need_access(c,ch,uid):
    if not can_access(c,ch,uid): fail(403,'forbidden')
def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(0,eid,frame.get('type','user.updated'),json.dumps(frame)))

def file_obj(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(x) for x in c.execute('select * from files where message_id=? order by pos',(mid,)).fetchall()]

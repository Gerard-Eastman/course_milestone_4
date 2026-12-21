import os, sqlite3, json, base64, hashlib, secrets, re, datetime, traceback
from contextlib import contextmanager
DB='/app/data/huddle.db'
def db():
    c=sqlite3.connect(DB, timeout=10, isolation_level=None, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=10000')
    return c
CONN=db()
@contextmanager
def tx():
    CONN.execute('BEGIN IMMEDIATE')
    try:
        yield CONN
        CONN.execute('COMMIT')
    except Exception:
        CONN.execute('ROLLBACK'); raise
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
async def parse_body(req):
    raw=await req.read()
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be an object')
    return x
def user_obj(r):
    return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws_obj(r):
    return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived']),'created_by':r['created_by'],'created_at':r['created_at']}
def message_obj(r):
    u=CONN.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rs=[]
    for q in CONN.execute('select emoji,user_id from reactions where message_id=? order by rowid',(r['id'],)):
        z=next((a for a in rs if a['emoji']==q['emoji']),None)
        if z is None: z={'emoji':q['emoji'],'count':0,'user_ids':[]}; rs.append(z)
        z['count']+=1; z['user_ids'].append(q['user_id'])
    mentions=[x['user_id'] for x in CONN.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],)) if x['user_id']!=r['author_id']]
    mentions=[x for x in mentions if x!=r['author_id']]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':CONN.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':rs,'mentions':mentions}
def role_of(uid,wid):
    r=CONN.execute('select role from members where user_id=? and workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(uid,cid):
    c=CONN.execute('select * from channels where id=?',(cid,)).fetchone()
    if not c:return False
    if c['is_dm']: return CONN.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone() is not None
    return CONN.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone() is not None or (not c['is_private'] and role_of(uid,c['workspace_id']) is not None)
def head(c,cid):
    r=c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone(); return r['n']
def emit(c,cid,kind,fields):
    eid=head(c,cid)+1; frame={'type':kind,'event_id':eid,'channel_id':cid}; frame.update(fields)
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(frame)))
    return frame
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x[0]!=name or not is_int(x[1]): fail(400,'invalid cursor')
        return x[1]
    except Failure: raise
    except Exception: fail(400,'invalid cursor')
def read_state(uid,cid):
    r=CONN.execute('select * from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':CONN.execute('select count(*) from events where channel_id=? and event_id>?',(cid,last)).fetchone()[0],'mention_count':0}
def resolve_mentions(c,body,author,cid,wid):
    out=set()
    for m in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body):
        if m in ('channel','here'): 
            rows=c.execute('select user_id from channel_members where channel_id=?',(cid,)).fetchall(); out.update(x['user_id'] for x in rows if x['user_id']!=author)
        else:
            u=c.execute('select id from users where username=?',(m,)).fetchone()
            if u and u['id']!=author and role_of(u['id'],wid) and can_access(u['id'],cid): out.add(u['id'])
    return list(out)
def user_by_id(uid):
    return CONN.execute('select * from users where id=?',(uid,)).fetchone()
def get_ws(slug):
    r=CONN.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def get_channel(cid):
    r=CONN.execute('select * from channels where id=?',(cid,)).fetchone()
    if not r: fail(404,'channel not found')
    return r
def is_ch_member(uid,cid):
    return CONN.execute('select 1 from channel_members where user_id=? and channel_id=?',(uid,cid)).fetchone() is not None
def not_archived(c):
    if c['is_archived']: fail(423,'channel is archived')
def member_obj(r):
    u=user_by_id(r['user_id'])
    return {'user_id':r['user_id'],'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'invited_user_id':r['invited_user_id'],'created_by':r['created_by'],'created_at':r['created_at']}
def can_access(uid,cid):
    c=CONN.execute('select * from channels where id=?',(cid,)).fetchone()
    if not c: return False
    if c['is_dm']: return is_ch_member(uid,cid)
    return is_ch_member(uid,cid) or (not c['is_private'] and role_of(uid,c['workspace_id']) in ('owner','admin','member'))
def need_access(uid,cid):
    if not can_access(uid,cid): fail(403,'forbidden')

def resolve_mentions(c,body,author,cid,wid):
    out=[]
    for m in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',body):
        ids=[]
        if m=='channel':
            ids=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,)).fetchall()]
        else:
            u=c.execute('select id from users where username=?',(m,)).fetchone()
            if u and role_of(u['id'],wid): ids=[u['id']]
        for uid in ids:
            if uid != author and uid not in out:
                out.append(uid)
    return out
def read_state(uid,cid):
    r=CONN.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    unread=CONN.execute('select count(*) n from messages where channel_id=? and deleted=0 and event_id>?',(cid,last)).fetchone()['n']
    mentions=CONN.execute('select count(distinct m.id) n from messages m join mentions x on x.message_id=m.id where m.channel_id=? and m.deleted=0 and m.event_id>? and x.user_id=?',(cid,last,uid)).fetchone()['n']
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
def file_obj(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
def files_of(mid):
    return [file_obj(x) for x in CONN.execute('select * from files where message_id=? order by pos',(mid,)).fetchall()]
def resolve_mentions(c,body,author,cid,wid):
    out=[]
    for token in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        base=token.split('-',1)[0]
        g=c.execute('select id from groups where workspace_id=? and handle=?',(wid,token)).fetchone()
        if g: ids=[x['user_id'] for x in c.execute('select user_id from group_members where group_id=? order by rowid',(g['id'],))]
        elif base=='channel': ids=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,))]
        elif base=='here': ids=[x['user_id'] for x in c.execute('select cm.user_id from channel_members cm join presence p on p.user_id=cm.user_id where cm.channel_id=? group by cm.user_id order by min(cm.rowid)',(cid,))]
        else:
            u=c.execute('select id from users where username=?',(base,)).fetchone()
            ids=[u['id']] if u and role_of(u['id'],wid) else []
        for uid in ids:
            if uid != author and uid not in out:
                out.append(uid)
    return out
def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute('insert into events(channel_id,event_id,kind,payload) values(0,?,?,?)',(eid,frame.get('type'),json.dumps(frame)))

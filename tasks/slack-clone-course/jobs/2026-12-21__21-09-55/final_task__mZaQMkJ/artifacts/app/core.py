import sqlite3, os, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
def db():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB_PATH,check_same_thread=False,isolation_level=None,timeout=10)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
    return c
CONN=db()
ON_COMMIT=[]
_EMITTED=False
def tx():
    class T:
        def __enter__(self):
            global _EMITTED
            CONN.execute('BEGIN IMMEDIATE'); _EMITTED=False; return CONN
        def __exit__(self,t,v,b):
            if t: CONN.execute('ROLLBACK')
            else:
                CONN.execute('COMMIT')
                if _EMITTED:
                    for f in list(ON_COMMIT):
                        try: f()
                        except Exception: pass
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
    except Exception: fail(400,'invalid json')
    if not isinstance(x,dict): fail(400,'body must be object')
    return x
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def user_by_id(uid):
    return CONN.execute('select * from users where id=?',(uid,)).fetchone()
def ws_obj(r):
    return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
    r=CONN.execute('select role from members where user_id=? and workspace_id=?',(uid,wid)).fetchone()
    return r['role'] if r else None
def can_access(uid,cid,write=False):
    c=CONN.execute('select * from channels where id=?',(cid,)).fetchone()
    if not c:return None
    if c['is_dm']:
        ok=CONN.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone()
    else:
        role=role_of(uid,c['workspace_id'])
        ok=role in ('owner','admin','member')
        if c['is_private'] or role=='guest':
            ok=CONN.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone()
    if not ok: fail(403,'forbidden')
    if write and c['is_archived']: fail(423,'channel archived')
    return c
def head(cid):
    r=CONN.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()
    return int(r['n'])
def mark_emitted():
    global _EMITTED
    _EMITTED=True
def emit(cid,kind,fields):
    global _EMITTED
    _EMITTED=True
    eid=head(cid)+1
    frame={'type':kind,'event_id':eid,'channel_id':cid}; frame.update(fields)
    CONN.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(frame)))
    return eid,frame
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps([name,int(last)]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x[0]!=name: raise ValueError()
        return int(x[1])
    except Exception: fail(400,'invalid cursor')
def message_obj(r):
    if r is None:return None
    d=dict(r); mid=int(d['id'])
    author=user_by_id(d['author_id'])
    rr=CONN.execute('select emoji,user_id from reactions where message_id=? order by rowid',(mid,)).fetchall()
    rx=[]
    for x in rr:
        z=next((v for v in rx if v['emoji']==x['emoji']),None)
        if z is None: z={'emoji':x['emoji'],'count':0,'user_ids':[]}; rx.append(z)
        z['count']+=1; z['user_ids'].append(int(x['user_id']))
    return {'id':mid,'channel_id':int(d['channel_id']),'author_id':int(d['author_id']),'author':user_obj(author),'body':'' if d.get('deleted') else d['body'],'parent_id':d['parent_id'],'reply_count':CONN.execute('select count(*) n from messages where parent_id=? and deleted=0',(mid,)).fetchone()['n'],'created_at':d['created_at'],'edited_at':d['edited_at'],'files':files_of(mid),'reactions':rx,'mentions':[int(x['user_id']) for x in CONN.execute('select user_id from mentions where message_id=? order by rowid',(mid,))]}
def resolve_mentions(body,channel,author):
    out=[]
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body):
        for r in CONN.execute('select u.id from users u join members m on m.user_id=u.id where m.workspace_id=? and u.username=?',(channel['workspace_id'],name)):
            if r['id']!=author and (not channel['is_private'] or CONN.execute('select 1 from channel_members where channel_id=? and user_id=?',(channel['id'],r['id'])).fetchone()) and r['id'] not in out: out.append(r['id'])
    return out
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
def member_obj(r):
    u=user_by_id(r['user_id'])
    o=user_obj(u)
    return {'user_id':int(r['user_id']),'role':r['role'],'username':o['username'],'display_name':o['display_name'],'user':o}
def invitation_obj(r):
    exp=r['expires_at']
    expires_at=None
    if exp is not None:
        try:
            expires_at=datetime.fromtimestamp(float(exp),timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
        except Exception:
            expires_at=exp
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':expires_at,'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}
def need_access(uid,cid):
    c=get_channel(cid)
    if not can_access(uid,cid): fail(403,'forbidden')
    return c
def resolve_mentions(body,channel,author):
    pat=re.compile(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])')
    out=[]
    for m in pat.finditer(body):
        name=m.group(1)
        if name=='channel':
            rs=CONN.execute('select user_id from channel_members where channel_id=? order by rowid',(channel['id'],)).fetchall()
        else:
            rs=CONN.execute('select u.id as user_id from users u join members m on m.user_id=u.id where m.workspace_id=? and u.username=?',(channel['workspace_id'],name)).fetchall()
        for x in rs:
            uid=int(x['user_id'])
            if uid!=author and uid not in out: out.append(uid)
    return out
def read_state(uid,cid):
    r=CONN.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=int(r['last_read_event_id']) if r else 0
    u=CONN.execute('select count(*) n from messages where channel_id=? and deleted=0 and event_id>?',(cid,last)).fetchone()['n']
    m=CONN.execute('select count(distinct x.message_id) n from mentions x join messages z on z.id=x.message_id where z.channel_id=? and z.deleted=0 and z.event_id>? and x.user_id=?',(cid,last,uid)).fetchone()['n']
    return {'channel_id':int(cid),'last_read_event_id':last,'unread_count':int(u),'mention_count':int(m)}
def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(mid):
    return [file_obj(x) for x in CONN.execute('select * from files where message_id=? order by pos',(mid,)).fetchall()]
def resolve_mentions(body,channel,author):
    out=[]
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        token=m.group(1); ids=[]
        g=CONN.execute('select id from groups where workspace_id=? and handle=?',(channel['workspace_id'],token)).fetchone()
        if g: ids=[x['user_id'] for x in CONN.execute('select cm.user_id from group_members gm join channel_members cm on cm.user_id=gm.user_id where gm.group_id=? and cm.channel_id=? order by gm.rowid',(g['id'],channel['id'])).fetchall()]
        else:
            name=token.split('-',1)[0]
            if name=='channel': ids=[x['user_id'] for x in CONN.execute('select user_id from channel_members where channel_id=? order by rowid',(channel['id'],)).fetchall()]
            elif name=='here': ids=[x['user_id'] for x in CONN.execute('select distinct cm.user_id from channel_members cm join presence p on p.user_id=cm.user_id where cm.channel_id=? order by cm.rowid',(channel['id'],)).fetchall()]
            else:
                x=CONN.execute('select u.id from users u join members m on m.user_id=u.id where m.workspace_id=? and u.username=?',(channel['workspace_id'],name)).fetchone()
                if x: ids=[x['id']]
        for x in ids:
            x=int(x)
            if x!=author and x not in out: out.append(x)
    return out
def emit_global(frame):
    global _EMITTED
    _EMITTED=True
    eid=head(0)+1
    frame=dict(frame)
    CONN.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(0,eid,frame.get('type','user.updated'),json.dumps(frame)))
    return eid
def can_reach(c,uid):
    try:
        can_access(uid,c['id'])
        return True
    except Failure:
        pass
    if c['is_private'] or c['is_dm']: return False
    w=CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    return bool(w and w['join_mode']=='open' and role_of(uid,w['id']) is None)
def can_read_file(r,uid):
    if int(r['uploader_id'])==int(uid): return True
    if r['message_id'] is None: return False
    m=CONN.execute('select * from messages where id=?',(r['message_id'],)).fetchone()
    if not m or m['deleted']: return False
    c=get_channel(m['channel_id'])
    return bool(can_access(uid,c['id']))
def scrub_events(c,m):
    rows=CONN.execute("select seq,payload from events where channel_id=? and event_id>=? and kind in ('message.created','message.reply','message.updated')",(c['id'],m['event_id'])).fetchall()
    for r in rows:
        try:
            f=json.loads(r['payload'])
            if f.get('message',{}).get('id')==m['id']:
                f['message']['body']=''; f['message']['files']=[]
                CONN.execute('update events set payload=? where seq=?',(json.dumps(f),r['seq']))
        except Exception: pass

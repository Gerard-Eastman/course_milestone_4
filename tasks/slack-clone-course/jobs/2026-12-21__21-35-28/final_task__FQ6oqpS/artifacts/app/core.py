import sqlite3, json, os, re, base64, hashlib, secrets
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
ON_COMMIT=[]
_TX_EMITTED=False
def db():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB_PATH,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
    return c
def tx():
    c=db()
    class T:
        def __enter__(self):
            global _TX_EMITTED
            c.execute('BEGIN IMMEDIATE'); _TX_EMITTED=False; return c
        def __exit__(self,t,v,b):
            global _TX_EMITTED
            if t: c.execute('ROLLBACK')
            else:
                c.execute('COMMIT')
                if _TX_EMITTED:
                    for f in ON_COMMIT:
                        try:f()
                        except Exception:pass
            c.close()
    return T()
class Failure(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
def parse_body(request):
    raw= request.get('raw_body',b'')
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,'invalid json')
    if not isinstance(x,dict): fail(400,'body must be object')
    return x
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x):
    if is_int(x): return x
    if isinstance(x,str) and x.isdigit(): return int(x)
    return None
def user_obj(r):
    if not r: return None
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def user_by_id(uid):
    c=db(); r=c.execute('select * from users where id=?',(uid,)).fetchone(); c.close(); return user_obj(r)
def token_user(token):
    if not token:return None
    c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone(); c.close(); return r
def ws_obj(r):
    return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
    c=db(); r=c.execute('select role from members where user_id=? and workspace_id=?',(uid,wid)).fetchone(); c.close(); return r['role'] if r else None
def can_access(uid,cid,write=False):
    c=db(); r=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not r: c.close(); return None
    role=c.execute('select role from members where user_id=? and workspace_id=?',(uid,r['workspace_id'])).fetchone()
    cm=c.execute('select 1 from channel_members where user_id=? and channel_id=?',(uid,cid)).fetchone()
    ok=bool(cm) or (not r['is_private'] and bool(role))
    c.close()
    return r if ok else False
def head(cid):
    c=db(); r=c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone(); c.close(); return r['n']
def emit(c,cid,kind,fields):
    eid=c.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(cid,)).fetchone()['n']
    p={'type':kind,'event_id':eid,'channel_id':cid}; p.update(fields)
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(p)))
    global _TX_EMITTED
    _TX_EMITTED=True
    return eid,p
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        s=cur+'='*((4-len(cur)%4)%4); x=json.loads(base64.urlsafe_b64decode(s))
        if x[0]!=name or not is_int(x[1]): fail(400,'invalid cursor')
        return x[1]
    except Failure: raise
    except Exception: fail(400,'invalid cursor')
def read_state(uid,cid):
    c=db()
    r=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=r['last_read_event_id'] if r else 0
    h=c.execute('select coalesce(max(event_id),0) h from events where channel_id=?',(cid,)).fetchone()['h']
    effective=min(last,h)
    rows=c.execute("select e.event_id,json_extract(e.payload,'$.message.id') mid from events e where e.channel_id=? and e.event_id>? and e.kind in ('message.created','message.reply') order by e.event_id",(cid,effective)).fetchall()
    ids=[]
    for x in rows:
        if x['mid'] is not None and c.execute('select 1 from messages where id=? and channel_id=? and deleted=0',(x['mid'],cid)).fetchone():
            ids.append(x['mid'])
    ids=list(dict.fromkeys(ids))
    mentions=sum(1 for mid in ids if c.execute('select 1 from mentions where message_id=? and user_id=?',(mid,uid)).fetchone())
    c.close()
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':len(ids),'mention_count':mentions}

def get_ws(slug):
    c=db(); r=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); c.close()
    if not r: fail(404,'workspace not found')
    return r

def get_channel(cid):
    c=db(); r=c.execute('select * from channels where id=?',(as_id(cid),)).fetchone(); c.close()
    if not r: fail(404,'channel not found')
    return r

def is_ch_member(uid,cid):
    c=db(); r=c.execute('select 1 from channel_members where user_id=? and channel_id=?',(uid,cid)).fetchone(); c.close()
    return bool(r)

def can_access(uid,c):
    if not c: return False
    if is_ch_member(uid,c['id']): return True
    if c['is_private'] or c['is_dm']: return False
    return role_of(uid,c['workspace_id']) in ('owner','admin','member')

def need_access(uid,c):
    if not can_access(uid,c): fail(403,'forbidden')
    return c

def not_archived(c):
    if c and c['is_archived']: fail(423,'channel archived')
    return c

def message_obj_conn(c,r):
    author=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    groups=[]
    for x in c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(r['id'],)).fetchall():
        g=next((z for z in groups if z['emoji']==x['emoji']),None)
        if not g:
            g={'emoji':x['emoji'],'count':0,'user_ids':[]}; groups.append(g)
        g['count']+=1; g['user_ids'].append(x['user_id'])
    mentions=[x['user_id'] for x in c.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],)).fetchall()]
    files=[file_obj(x) for x in c.execute('select * from files where message_id=? order by pos',(r['id'],)).fetchall()]
    rc=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(author),'body':r['body'],'parent_id':r['parent_id'],'reply_count':rc,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':groups,'mentions':mentions}

def message_obj(r):
    c=db()
    author=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    reps=c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(r['id'],)).fetchall()
    groups=[]
    for x in reps:
        g=next((z for z in groups if z['emoji']==x['emoji']),None)
        if not g:
            g={'emoji':x['emoji'],'count':0,'user_ids':[]}; groups.append(g)
        g['count']+=1; g['user_ids'].append(x['user_id'])
    mentions=[x['user_id'] for x in c.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],)).fetchall()]
    rc=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
    c.close()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(author),'body':r['body'],'parent_id':r['parent_id'],'reply_count':rc,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':groups,'mentions':mentions}

def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(mid):
    c=db(); rows=c.execute('select * from files where message_id=? order by pos',(mid,)).fetchall(); c.close()
    return [file_obj(x) for x in rows]

def emit_global(c,frame):
    eid=c.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=0').fetchone()['n']
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(0,eid,frame.get('type'),json.dumps(frame)))
    return eid,frame

def can_reach(c,uid):
    if can_access(uid,c): return True
    if c['is_private'] or c['is_dm']: return False
    role=role_of(uid,c['workspace_id'])
    if role: return False
    x=db(); w=x.execute('select join_mode from workspaces where id=?',(c['workspace_id'],)).fetchone(); x.close()
    return bool(w and w['join_mode']=='open')

def can_read_file(f,uid):
    if f['uploader_id']==uid: return True
    if f['message_id'] is None: return False
    c=db(); m=c.execute('select * from messages where id=?',(f['message_id'],)).fetchone(); ch=c.execute('select * from channels where id=?',(m['channel_id'],)).fetchone() if m else None; x=bool(m and not m['deleted'] and ch and can_access(uid,ch)); c.close()
    return x

def scrub_events(c,m):
    rows=c.execute("select seq,payload from events where channel_id=? and kind in ('message.created','message.reply','message.updated')",(m['channel_id'],)).fetchall()
    for r in rows:
        try:
            p=json.loads(r['payload'])
            if p.get('message',{}).get('id')==m['id']:
                p['message']['body']=''
                p['message']['files']=[]
                c.execute('update events set payload=? where seq=?',(json.dumps(p),r['seq']))
        except Exception:
            pass

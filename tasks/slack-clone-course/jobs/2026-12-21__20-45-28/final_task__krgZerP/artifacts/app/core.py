import sqlite3, os, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB_PATH='/app/data/huddle.db'
def db():
    c=sqlite3.connect(DB_PATH, isolation_level=None, check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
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
def parse_body(request):
    async def inner():
        if not request.content_length: return {}
        try: x=await request.json()
        except Exception: fail(400,'invalid json')
        if not isinstance(x,dict): fail(400,'body must be object')
        return x
    return inner()
def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.')+f'{datetime.now(timezone.utc).microsecond//1000:03d}Z'
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def user_obj(r):
    return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def user_by_id(c,i): return c.execute('SELECT * FROM users WHERE id=?',(i,)).fetchone()
def role_of(c,w,u):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone()
    return r['role'] if r else None
def ws_obj(r): return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
    return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def password_hash(p,s): return hashlib.pbkdf2_hmac('sha256',p.encode(),s,120000)
def token(c,u):
    t=secrets.token_urlsafe(32); c.execute('INSERT INTO tokens(token,user_id) VALUES(?,?)',(t,u)); return t
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(x):
    try: return json.loads(base64.urlsafe_b64decode(x+'='*((4-len(x)%4)%4)))
    except Exception: fail(400,'invalid cursor')
def head(c,ch):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone(); return r['n']
def can_access(c,u,ch,write=False):
    r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
    if not r: fail(404,'channel not found')
    if r['is_dm']:
        ok=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone()
    else:
        role=role_of(c,r['workspace_id'],u)
        joined=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone()
        ok=bool(joined) or (role in ('owner','admin','member') and not r['is_private'])
    if not ok: fail(403,'forbidden')
    if write and r['is_archived']: fail(423,'channel archived')
    return r
def emit(c,ch,kind,fields):
    eid=head(c,ch)+1
    payload={'type':kind,'event_id':eid,'channel_id':ch}; payload.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(ch,eid,kind,json.dumps(payload)))
    return eid
def message_obj(c,r):
    a=user_by_id(c,r['author_id'])
    return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(a),'body':'' if r['deleted'] else r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[],'mentions':[x['user_id'] for x in c.execute('SELECT user_id FROM mentions WHERE message_id=?',(r['id'],))]}
_old_message_obj=message_obj
def message_obj(c,r):
 x=_old_message_obj(c,r)
 x['mentions']=[int(z['user_id']) for z in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()]
 return x
def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(x) for x in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]
_prev_message_obj=message_obj
def message_obj(c,r):
    x=_prev_message_obj(c,r)
    x['files']=files_of(c,r['id'])
    return x
def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame['type'],json.dumps(frame)))
def can_reach(c,ch,u):
    if ch['is_dm']:
        return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone())
    if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone(): return True
    role=role_of(c,ch['workspace_id'],u)
    if role in ('owner','admin','member') and not ch['is_private']: return True
    w=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    return bool(w and w['join_mode']=='open' and role is None and not ch['is_private'])
def can_read_file(c,r,u):
    if r['uploader_id']==u: return True
    if r['message_id'] is None: return False
    m=c.execute('SELECT * FROM messages WHERE id=?',(r['message_id'],)).fetchone()
    if not m or m['deleted']: return False
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    return bool(ch and can_access(c,u,ch['id']))
def scrub_events(c,m):
    import json
    rows=c.execute("SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=? AND kind IN ('message.created','message.reply','message.updated')",(m['channel_id'],m['event_id'] or 0)).fetchall()
    for r in rows:
        try:
            f=json.loads(r['payload'])
            if f.get('message',{}).get('id')==m['id']:
                f['message']['body']=''; f['message']['files']=[]
                c.execute('UPDATE events SET payload=? WHERE seq=?',(json.dumps(f),r['seq']))
        except Exception: pass

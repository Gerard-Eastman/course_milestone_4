import sqlite3, json, base64, hashlib, secrets, re, datetime, os
DB='/app/data/huddle.db'
_conn=None
ONLINE_USERS=set()
def db():
 global _conn
 if _conn is None:
  os.makedirs('/app/data',exist_ok=True)
  _conn=sqlite3.connect(DB,check_same_thread=False,isolation_level=None,timeout=10)
  _conn.row_factory=sqlite3.Row
  _conn.execute('PRAGMA journal_mode=WAL'); _conn.execute('PRAGMA busy_timeout=10000')
 return _conn
def tx():
 class T:
  def __enter__(self):
   db().execute('BEGIN IMMEDIATE'); return db()
  def __exit__(self,t,v,b):
   db().execute('ROLLBACK' if t else 'COMMIT')
 return T()
class AppFail(Exception):
 def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise AppFail(status,msg)
def parse_body(raw):
 if not raw:return {}
 try:
  x=json.loads(raw)
  if not isinstance(x,dict): fail(400,'body must be an object')
  return x
 except AppFail: raise
 except Exception: fail(400,'invalid json')
def now():
 return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def user_obj(r):
 return {k:(r[k] or '') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws_obj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_obj(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
 r=db().execute('select role from members where user_id=? and workspace_id=?',(uid,wid)).fetchone()
 return r['role'] if r else None
def can_access(uid,cid):
 r=db().execute('select c.*,m.user_id cm from channels c left join channel_members m on m.channel_id=? and m.user_id=? where c.id=?',(cid,uid,cid)).fetchone()
 if not r:return False
 if r['cm']:return True
 if r['is_dm']: return False
 return not r['is_private'] and role_of(uid,r['workspace_id']) in ('owner','admin','member')
def head(cid):
 r=db().execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone(); return r['n']
def emit(c,cid,kind,fields):
 eid=head(cid)+1
 p={'type':kind,'event_id':eid,'channel_id':cid};p.update(fields)
 c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,json.dumps(p)))
 return eid,p
def enc_cursor(name,last): return base64.urlsafe_b64encode(json.dumps({'n':name,'i':last}).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
 if not cur:return None
 try:
  x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4))); 
  if x.get('n')!=name or not is_int(x.get('i')): raise ValueError()
  return x['i']
 except: fail(400,'invalid cursor')
def read_state(uid,cid):
 r=db().execute('select * from read_state where user_id=? and channel_id=?',(uid,cid)).fetchone()
 last=r['last_read_event_id'] if r else 0
 unread=db().execute('select count(*) n from messages where channel_id=? and deleted=0 and coalesce(event_id,0)>?',(cid,last)).fetchone()['n']
 mention=db().execute('select count(*) n from messages m join mentions x on x.message_id=m.id where m.channel_id=? and m.deleted=0 and coalesce(m.event_id,0)>? and x.user_id=?',(cid,last,uid)).fetchone()['n']
 return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mention}
def message_obj(r):
 d=dict(r); d['author']=user_obj(db().execute('select * from users where id=?',(d['author_id'],)).fetchone())
 d['parent_id']=d.get('parent_id'); d['reply_count']=db().execute('select count(*) n from messages where parent_id=? and deleted=0',(d['id'],)).fetchone()['n']
 d['files']=[]
 for f in db().execute('select u.* from uploads u join message_files mf on mf.file_id=cast(u.id as text) where mf.message_id=? order by mf.rowid',(d['id'],)):
  fd={k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}; fd['id']=int(fd['id']); d['files'].append(fd)
 d['reactions']=[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in db().execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(d['id'],x['emoji']))]} for x in db().execute('select emoji,count(*) n from reactions where message_id=? group by emoji order by min(rowid)', (d['id'],))]
 d['mentions']=[x['user_id'] for x in db().execute('select user_id from mentions where message_id=? order by rowid',(d['id'],))]
 return {k:d.get(k) for k in ('id','channel_id','author_id','author','body','parent_id','reply_count','created_at','edited_at','files','reactions','mentions')}
def resolve_mentions(c,mid,body,author,cid):
 import re
 seen=set()
 for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
  if name in ('channel','channel-x'):
   rows=c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,)).fetchall()
   ids=[x['user_id'] for x in rows if x['user_id']!=author]
  elif name=='here':
   ids=[]
   rows=c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,)).fetchall()
   online={x['user_id'] for x in c.execute('select user_id from ws_presence')}
   ids=[x['user_id'] for x in rows if x['user_id']!=author and x['user_id'] in online]
  else:
   gr=c.execute('select user_ids from groups where handle=? and workspace_id=(select workspace_id from channels where id=?)',(name,cid)).fetchone()
   if gr:
    ids=[x for x in __import__('json').loads(gr['user_ids'] or '[]') if x!=author and c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,x)).fetchone()]
   else:
    base=name[:-2] if name.endswith('-x') else name
    r=c.execute('select u.id from users u join members m on m.user_id=u.id join channels ch on ch.workspace_id=m.workspace_id where u.username=? and ch.id=? and u.id!=?',(base,cid,author)).fetchone()
    ids=[r['id']] if r else []
  for uid in ids:
   if uid not in seen:
    c.execute('insert or ignore into mentions(message_id,user_id) values(?,?)',(mid,uid));seen.add(uid)

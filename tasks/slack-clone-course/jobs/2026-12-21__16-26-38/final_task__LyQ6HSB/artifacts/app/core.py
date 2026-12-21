import os, sqlite3, json, base64, hashlib, hmac, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
_conn=None
def db():
 global _conn
 if _conn is None:
  os.makedirs('/app/data',exist_ok=True); _conn=sqlite3.connect(DB,check_same_thread=False,isolation_level=None)
  _conn.row_factory=sqlite3.Row; _conn.execute('PRAGMA journal_mode=WAL'); _conn.execute('PRAGMA busy_timeout=10000')
  if os.path.exists('/app/schema.sql'): _conn.executescript(open('/app/schema.sql').read())
 return _conn
class Failure(Exception):
 def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise Failure(status,msg)
class tx:
 def __enter__(self):
  db().execute('BEGIN IMMEDIATE'); return db()
 def __exit__(self,t,v,b):
  db().execute('ROLLBACK' if t else 'COMMIT'); return False
def now():
 return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def parse_body(request):
 async def get():
  if not request.content_length: return {}
  try: x=await request.json()
  except Exception: fail(400,'invalid JSON')
  if not isinstance(x,dict): fail(400,'body must be an object')
  return x
 return get()
def user_obj(r):
 return {'id':int(r['id']),'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws_obj(r): return {'id':int(r['id']),'slug':r['slug'],'name':r['name'],'owner_id':int(r['owner_id']),'join_mode':r['join_mode']}
def channel_obj(r):
 return {'id':int(r['id']),'workspace_id':int(r['workspace_id']),'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(uid,wid):
 r=db().execute('SELECT role FROM members WHERE user_id=? AND workspace_id=?',(uid,wid)).fetchone()
 return r['role'] if r else None
def can_access(uid,cid,write=False):
 r=db().execute('SELECT c.*,w.owner_id,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,)).fetchone()
 if not r: fail(404,'channel not found')
 if write and r['is_archived']: fail(423,'channel is archived')
 if is_ch_member(uid,cid): return True
 return bool(not r['is_dm'] and not r['is_private'] and role_of(uid,r['workspace_id']) in ('owner','admin','member'))
def head(cid):
 r=db().execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone(); return int(r['n'])
def emit(c,cid,kind,fields):
 eid=head(cid)+1; frame={'type':kind,'event_id':eid,'channel_id':int(cid)}; frame.update(fields)
 c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(cid,eid,kind,json.dumps(frame,separators=(',',':'))))
 return eid,frame
def enc_cursor(name,last):
 return base64.urlsafe_b64encode(json.dumps({'l':int(last),'n':name},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
 try:
  x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4))); assert x['n']==name and is_int(x['l'])
  return int(x['l'])
 except Exception: fail(400,'invalid cursor')
def read_state(uid,cid):
 r=db().execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
 last=int(r['last_read_event_id']) if r else 0
 unread=db().execute('SELECT count(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(cid,last)).fetchone()['n']
 mention=db().execute('SELECT count(DISTINCT m.id) n FROM messages m JOIN mentions z ON z.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND z.user_id=?',(cid,last,uid)).fetchone()['n']
 return {'channel_id':int(cid),'last_read_event_id':last,'unread_count':int(unread),'mention_count':int(mention)}
def file_obj(r):
 return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(mid):
 return [file_obj(x) for x in db().execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]
def message_obj(r):
 a=db().execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 rr=db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()
 rx=[]
 for z in rr:
  q=next((x for x in rx if x['emoji']==z['emoji']),None)
  if q is None: q={'emoji':z['emoji'],'count':0,'user_ids':[]}; rx.append(q)
  q['count']+=1; q['user_ids'].append(int(z['user_id']))
 return {'id':int(r['id']),'channel_id':int(r['channel_id']),'author_id':int(r['author_id']),'author':user_obj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':int(db().execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']),'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(r['id']),'reactions':rx,'mentions':[int(x['user_id']) for x in db().execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],))]}
def resolve_mentions(body,uid,wid,cid):
 out=[]
 for token in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
  name=token.split('-',1)[0]
  g=db().execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(wid,token)).fetchone()
  if g: ids=[int(x['user_id']) for x in db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],))]
  elif name=='channel': ids=[int(x['user_id']) for x in db().execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,))]
  elif name=='here': ids=[int(x['user_id']) for x in db().execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,)) if db().execute('SELECT 1 FROM presence WHERE user_id=?',(x['user_id'],)).fetchone()]
  else:
   q=db().execute('SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE u.username=? AND m.workspace_id=?',(name,wid)).fetchone(); ids=[int(q['id'])] if q else []
  for i in ids:
   if i!=uid and i not in out: out.append(i)
 return [i for i in out if i != uid]
def user_by_id(uid):
 r=db().execute('SELECT * FROM users WHERE id=?',(as_id(uid),)).fetchone()
 if not r: fail(404,'user not found')
 return r
def member_obj(r):
 u=user_by_id(r['user_id'])
 return {'user_id':int(r['user_id']),'role':r['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def invitation_obj(r):
 return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}
def get_ws(slug):
 r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
 if not r: fail(404,'workspace not found')
 return r
def get_channel(cid):
 r=db().execute('SELECT * FROM channels WHERE id=?',(as_id(cid),)).fetchone()
 if not r: fail(404,'channel not found')
 return r
def is_ch_member(uid,cid):
 return bool(db().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone())
def need_access(uid,cid):
 if not can_access(uid,cid): fail(403,'forbidden')
 return get_channel(cid)
def not_archived(c):
 if c['is_archived']: fail(423,'channel is archived')

def emit_global(c,frame):
 r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=0').fetchone()
 eid=int(r['n'])+1
 c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame['type'],json.dumps(frame,separators=(',',':'))))
 return eid,frame

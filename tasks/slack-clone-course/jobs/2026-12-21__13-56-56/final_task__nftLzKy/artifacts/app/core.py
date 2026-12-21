import sqlite3,os,json,base64,datetime,secrets,re,hashlib
DB='/app/data/huddle.db'
ON_COMMIT=[]
_EMITTED=False
def db():
 os.makedirs('/app/data',exist_ok=True); c=sqlite3.connect(DB,timeout=10,isolation_level=None); c.row_factory=sqlite3.Row; c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=10000'); return c
from contextlib import contextmanager
@contextmanager
def tx():
 c=db()
 global _EMITTED
 try:
  _EMITTED=False; c.execute('BEGIN IMMEDIATE'); yield c; c.execute('COMMIT')
  if _EMITTED:
   for fn in ON_COMMIT:
    try: fn()
    except Exception: pass
 except:
  c.execute('ROLLBACK'); raise
 finally: c.close()
class Err(Exception):
 def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(s,m): raise Err(s,m)
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def parse_body(r):
 if not r.content_length: return {}
 try: x=json.loads((yield_bytes:=None) or '{}')
 except: x={}
async def body(r):
 if not r.content_length:return {}
 try:x=json.loads(await r.text())
 except:fail(400,'invalid JSON')
 if not isinstance(x,dict):fail(400,'body must be object')
 return x
def user_obj(x):
 return {k:x[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def user_by_id(i):
 c=db(); x=c.execute('SELECT * FROM users WHERE id=?',(i,)).fetchone(); c.close(); return x
def auth_user(token):
 c=db(); x=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return x
def token(): return secrets.token_urlsafe(32)
def as_id(v):
 return int(v) if isinstance(v,int) and not isinstance(v,bool) else (int(v) if isinstance(v,str) and v.isdigit() else None)
def ws_obj(x):
 return {'id':x['id'],'slug':x['slug'],'name':x['name'],'owner_id':x['owner_id'],'join_mode':x['join_mode']}
def channel_obj(x):
 return {'id':x['id'],'workspace_id':x['workspace_id'],'name':x['name'],'is_private':bool(x['is_private']),'is_dm':bool(x['is_dm']),'topic':x['topic'] or '','is_archived':bool(x['is_archived'])}
def get_ws(slug):
 c=db(); x=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); c.close()
 if not x: fail(404,'workspace not found')
 return x
def get_channel(i):
 c=db(); x=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone(); c.close()
 if not x: fail(404,'channel not found')
 return x
def role_of(w,u):
 c=db(); x=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone(); c.close(); return x['role'] if x else None
def is_ch_member(ch,u):
 c=db(); x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone(); c.close(); return bool(x)
def member_obj(x):
 u=user_by_id(x['user_id'])
 return {'user_id':x['user_id'],'role':x['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}
def invitation_obj(x):
 return {'code':x['code'],'workspace_id':x['workspace_id'],'max_uses':x['max_uses'],'uses':x['uses'],'expires_at':x['expires_at'],'invited_user_id':x['invited_user_id'],'created_by':x['created_by'],'created_at':x['created_at']}
def not_archived(ch):
 if ch['is_archived']: fail(423,'channel archived')
def can_access(uid,ch):
 if is_ch_member(ch['id'],uid): return True
 return (not ch['is_private'] and not ch['is_dm'] and role_of(ch['workspace_id'],uid) in ('owner','admin','member'))
def need_access(uid,ch):
 if not can_access(uid,ch): fail(403,'channel access')
def enc_cursor(kind,i):
 return base64.urlsafe_b64encode(json.dumps({'kind':kind,'id':int(i)},separators=(',',':')).encode()).decode().rstrip('=')
def dec_cursor(v,kind):
 try:
  z=json.loads(base64.urlsafe_b64decode(v+'='*((4-len(v)%4)%4)))
  if z.get('kind')!=kind or not isinstance(z.get('id'),int) or isinstance(z.get('id'),bool) or z['id']<=0: raise ValueError()
  return z['id']
 except Exception: fail(400,'invalid cursor')
def message_obj(x):
 c=db()
 au=c.execute('SELECT * FROM users WHERE id=?',(x['author_id'],)).fetchone()
 rc=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(x['id'],)).fetchone()['n']
 rs=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(x['id'],)).fetchall()
 c.close()
 groups=[]
 for z in rs:
  g=next((q for q in groups if q['emoji']==z['emoji']),None)
  if not g:g={'emoji':z['emoji'],'count':0,'user_ids':[]};groups.append(g)
  g['count']+=1;g['user_ids'].append(z['user_id'])
 c2=db(); ment=[z['user_id'] for z in c2.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(x['id'],)).fetchall()]; c2.close()
 return {'id':x['id'],'channel_id':x['channel_id'],'author_id':x['author_id'],'author':user_obj(au),'body':x['body'],'parent_id':x['parent_id'],'reply_count':rc,'created_at':x['created_at'],'edited_at':x['edited_at'],'files':files_of(x['id']),'reactions':groups,'mentions':ment}
def emit(c,channel_id,kind,fields):
 global _EMITTED
 _EMITTED=True
 eid=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(channel_id,)).fetchone()[0]
 payload={'type':kind,'event_id':eid,'channel_id':channel_id};payload.update(fields)
 c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(channel_id,eid,kind,json.dumps(payload)))
 return eid
def resolve_mentions(body,ch,author):
 c=db(); ws=c.execute('SELECT workspace_id FROM channels WHERE id=?',(ch,)).fetchone()['workspace_id']; members={x['user_id'] for x in c.execute('SELECT user_id FROM members WHERE workspace_id=?',(ws,)).fetchall()}; cm=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch,)).fetchall()]; users={x['username']:x['id'] for x in c.execute('SELECT username,id FROM users').fetchall()}; c.close()
 out=[]
 for z in re.finditer(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',body):
  n=z.group(1)
  ids=([x for x in cm if x!=author] if n=='channel' else ([users[n]] if n in users and users[n] in members and users[n]!=author else []))
  for i in ids:
   if i not in out: out.append(i)
 return out
def read_state(uid,ch):
 c=db(); r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,ch)).fetchone(); last=r['last_read_event_id'] if r else 0
 unread=c.execute('SELECT count(*) n FROM messages m WHERE m.channel_id=? AND m.deleted=0 AND EXISTS (SELECT 1 FROM events e WHERE e.channel_id=m.channel_id AND e.event_id=m.event_id AND e.event_id>?)',(ch,last)).fetchone()['n']; mention=c.execute('SELECT count(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND x.user_id=? AND EXISTS (SELECT 1 FROM events e WHERE e.channel_id=m.channel_id AND e.event_id=m.event_id AND e.event_id>?)',(ch,uid,last)).fetchone()['n'];c.close()
 return {'channel_id':ch,'last_read_event_id':last,'unread_count':unread,'mention_count':mention}
def resolve_mentions(body,ch,author):
 c=db(); row=c.execute('SELECT workspace_id FROM channels WHERE id=?',(ch,)).fetchone(); ws=row['workspace_id']; members={z['user_id'] for z in c.execute('SELECT user_id FROM members WHERE workspace_id=?',(ws,))}; cm=[z['user_id'] for z in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch,))]; users={z['username']:z['id'] for z in c.execute('SELECT username,id FROM users')}; c.close(); out=[]
 for z in re.finditer(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])',body):
  ids=[i for i in cm if i!=author] if z.group(1)=='channel' else ([users[z.group(1)]] if z.group(1) in users and users[z.group(1)] in members and users[z.group(1)]!=author else [])
  for i in ids:
   if i not in out: out.append(i)
 return out
def read_state(uid,ch):
 c=db(); z=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,ch)).fetchone(); last=z['last_read_event_id'] if z else 0; u=c.execute('SELECT count(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(ch,last)).fetchone()['n']; m=c.execute('SELECT count(DISTINCT messages.id) n FROM messages JOIN mentions ON mentions.message_id=messages.id WHERE messages.channel_id=? AND messages.deleted=0 AND messages.event_id>? AND mentions.user_id=?',(ch,last,uid)).fetchone()['n']; c.close(); return {'channel_id':ch,'last_read_event_id':last,'unread_count':u,'mention_count':m}
def file_obj(x):
 return {'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']}
def files_of(mid):
 c=db(); rows=c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall(); c.close(); return [file_obj(x) for x in rows]
def resolve_mentions(body,ch,author):
 c=db(); ws=c.execute('SELECT workspace_id FROM channels WHERE id=?',(ch,)).fetchone()['workspace_id']; cm=[z['user_id'] for z in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(ch,))]; members={z['user_id'] for z in c.execute('SELECT user_id FROM members WHERE workspace_id=?',(ws,))}; users={z['username']:z['id'] for z in c.execute('SELECT username,id FROM users')}; groups={z['handle']:z['id'] for z in c.execute('SELECT handle,id FROM groups WHERE workspace_id=?',(ws,))}; out=[]
 for z in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
  tok=z.group(1); ids=[]
  if tok in groups: ids=[q['user_id'] for q in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(groups[tok],)).fetchall() if q['user_id'] in cm]
  else:
   base=tok.split('-',1)[0]
   if base=='channel':ids=cm
   elif base=='here': online={q['user_id'] for q in c.execute('SELECT DISTINCT user_id FROM presence').fetchall()}; ids=[i for i in cm if i in online]
   elif base in users and users[base] in members:ids=[users[base]]
  for i in ids:
   if i!=author and i not in out:out.append(i)
 c.close();return out
def emit_global(c,frame):
 global _EMITTED
 _EMITTED=True
 eid=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=0').fetchone()[0]
 c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type'),json.dumps(frame)))

import sqlite3,os,hashlib,secrets,json,datetime,base64
DB='/app/data/huddle.db'
def db():
 c=sqlite3.connect(DB,timeout=10,isolation_level=None); c.row_factory=sqlite3.Row
 c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=10000'); return c
def now():
 return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def pwd(p,s=None):
 s=s or secrets.token_hex(16); return s,hashlib.pbkdf2_hmac('sha256',p.encode(),s.encode(),120000).hex()
def okpwd(p,s,h): return pwd(p,s)[1]==h
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def ch(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rr=[]
 for x in c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(r['id'],)).fetchall():
  z=next((q for q in rr if q['emoji']==x['emoji']),None)
  if z is None:z={'emoji':x['emoji'],'count':0,'user_ids':[]};rr.append(z)
  z['user_ids'].append(int(x['user_id']));z['count']=len(z['user_ids'])
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':rr,'mentions':[int(x['user_id']) for x in c.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],)).fetchall()]}
def file_obj(r):
 return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(c,mid):
 return [file_obj(x) for x in c.execute('select * from files where message_id=? order by pos',(mid,)).fetchall()]
def token(c,uid):
 t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,uid)); return t
def member(c,uid,wid):
 return c.execute('select * from members where user_id=? and workspace_id=?',(uid,wid)).fetchone()
def access(c,uid,cid,write=False):
 r=c.execute('select * from channels where id=?',(cid,)).fetchone()
 if not r:return None,None
 m=member(c,uid,r['workspace_id'])
 if not m:return None,r
 if m['role']=='guest' and not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone():return None,r
 cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone()
 if r['is_dm'] and not cm:return None,r
 if r['is_private'] and not cm:return None,r
 return r,m

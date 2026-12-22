import sqlite3,os,datetime,json
DB='/app/data/huddle.db'
def db():
 os.makedirs('/app/data',exist_ok=True); c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; c.execute('PRAGMA journal_mode=WAL')
 c.executescript('CREATE TABLE IF NOT EXISTS mentions(message_id INTEGER,user_id INTEGER);CREATE TABLE IF NOT EXISTS pins(id INTEGER PRIMARY KEY AUTOINCREMENT,message_id INTEGER UNIQUE,channel_id INTEGER,pinned_by INTEGER,pinned_at TEXT);CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0);CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT);CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,message_id INTEGER,pos INTEGER,created_at TEXT);')
 try:c.execute('ALTER TABLE messages ADD COLUMN event_id INTEGER DEFAULT 0')
 except sqlite3.OperationalError:pass
 return c
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def obj(r):
 return dict(r) if r else None
def user(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channel(r):
 d=dict(r); [d.__setitem__(k,bool(d[k])) for k in ('is_private','is_dm','is_archived')]; return d
def message(c,r):
 d=dict(r); d['author']=user(c.execute('select * from users where id=?',(r['author_id'],)).fetchone()); d['files']=[]; d['reactions']=[]; d['mentions']=[]; d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0]; return d

import json, os, re, sqlite3, hashlib, secrets, threading, time, datetime, urllib.parse, html
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
DB='/app/huddle.db'
lock=threading.RLock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS channel_seq(channel_id INTEGER PRIMARY KEY,seq INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0,created_at TEXT);
    '''); c.commit(); return c
def userobj(r):
    if not r: return None
    d=dict(r); d.pop('password',None)
    return d
def token_user(h):
    if not h.startswith('Bearer '): return None
    c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(h[7:],)).fetchone(); return r
def msgobj(c,r):
    if not r:return None
    u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rx=[]
    for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
        rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]})
    d=dict(r); d.pop('deleted',None); d['author']=userobj(u); d['parent_id']=d['parent_id']; d['reply_count']=c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]; d['files']=[]; d['reactions']=rx; d['mentions']=[]
    return d
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def send(self,code,obj=None,ctype='application/json'):
        b=(json.dumps(obj).encode() if obj is not None else b'')
        self.send_response(code); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length',0)); raw=self.rfile.read(n)
        try:return json.loads(raw or b'{}')
        except:return {}
    def auth(self):
        u=token_user(self.headers.get('Authorization','')); 
        if not u:self.send(401,{'error':'unauthorized'}); return None
        return u
    def route(self):
        return urllib.parse.urlparse(self.path)
    def do_OPTIONS(self): self.send(204)
    def do_GET(self):
        p=self.route(); path=p.path; q=urllib.parse.parse_qs(p.query); c=db()
        if path=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
        if path=='/': return self.send(200,HTML,'text/html; charset=utf-8')
        if path.startswith('/api/auth/me'):
            u=self.auth()
            if u:return self.send(200,{'user':userobj(u)})
            return
        if path.startswith('/api/users/'):
            u=self.auth()
            if not u:return
            r=c.execute('SELECT * FROM users WHERE id=?',(path.split('/')[-1],)).fetchone()
            return self.send(200,{'user':userobj(r)}) if r else self.send(404,{'error':'not found'})
        u=self.auth()
        if not u:return
        if path=='/api/workspaces':
            rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall()
            return self.send(200,{'workspaces':[dict(x) for x in rows]})
        m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not mem or mem['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            rows=c.execute('SELECT code,workspace_id,creator_id,invited_user_id,expires_at,max_uses,uses,created_at FROM invitations WHERE workspace_id=? AND revoked=0',(w['id'],)).fetchall()
            return self.send(200,{'invitations':[dict(x) for x in rows]})
        m=re.match(r'^/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return self.send(404,{'error':'not found'})
            ch=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
            return self.send(200,{'workspace':dict(w),'channels':[dict(x) for x in ch],'read_state':[]})
        m=re.match(r'^/api/channels/(\d+)/messages$',path)
        if m:
            rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT 200',(m.group(1),)).fetchall()
            return self.send(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'^/api/messages/(\d+)/replies$',path)
        if m:
            rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),))
            return self.send(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'^/api/workspaces/([^/]+)/members$',path)
        if m:
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return self.send(404,{'error':'not found'})
            rows=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
            return self.send(200,{'members':[dict(x) for x in rows]})
        m=re.match(r'^/api/channels/(\d+)/members$',path)
        if m:
            rows=c.execute('SELECT u.* FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(m.group(1),))
            return self.send(200,{'members':[userobj(x) for x in rows]})
        if path=='/api/search':
            term='%'+q.get('q',[''])[0]+'%'; rows=c.execute('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY id DESC LIMIT 50',(term,)).fetchall()
            return self.send(200,{'results':[msgobj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'^/api/channels/(\d+)/pins$',path)
        if m:
            rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC',(m.group(1),)).fetchall()
            return self.send(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        m=re.match(r'^/api/channels/(\d+)/read$',path)
        if m:
            return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
        m=re.match(r'^/api/files/(\d+)/download$',path)
        if m:
            f=c.execute('SELECT * FROM files WHERE id=?',(m.group(1),)).fetchone()
            if not f:return self.send(404,{'error':'not found'})
            b=bytes(f['data']); self.send_response(200); self.send_header('Content-Type',f['content_type'] or 'application/octet-stream'); self.send_header('Content-Disposition','attachment; filename="'+f['filename'].replace('"','')+'"'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
        m=re.match(r'^/api/files/(\d+)$',path)
        if m:
            f=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(m.group(1),)).fetchone()
            return self.send(200,{'file':dict(f)}) if f else self.send(404,{'error':'not found'})
        return self.send(404,{'error':'not found'})
    def do_POST(self):
        path=self.route().path; c=db(); b={} if path=='/api/files' else self.body()
        if path=='/api/files':
            u=self.auth()
            if not u:return
            length=int(self.headers.get('Content-Length','0'))
            if length>11*1024*1024:return self.send(413,{'error':'file too large'})
            raw=self.rfile.read(length); ct=self.headers.get('Content-Type','')
            if 'boundary=' not in ct:return self.send(400,{'error':'multipart required'})
            boundary=ct.split('boundary=',1)[1].encode(); parts=raw.split(b'--'+boundary)
            part=next((x for x in parts if b'filename=' in x),None)
            if not part:return self.send(400,{'error':'file required'})
            head,data=part.split(b'\r\n\r\n',1); data=data.rsplit(b'\r\n',1)[0]
            mm=re.search(br'filename="([^"]*)"',head); filename=(mm.group(1).decode(errors='replace') if mm else 'upload')
            cm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I); typ=(cm.group(1).decode() if cm else 'application/octet-stream')
            if len(data)>10*1024*1024:return self.send(413,{'error':'file too large'})
            c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,typ,len(data),now(),data)); c.commit(); fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            return self.send(201,{'file':dict(c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone())})
        if path=='/api/auth/register':
            un=b.get('username',''); pw=b.get('password','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid registration'})
            try:
                c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); c.commit()
            except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
            u=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone(); t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id'])); c.commit()
            return self.send(201,{'user':userobj(u),'token':t})
        if path=='/api/auth/login':
            u=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
            if not u:return self.send(401,{'error':'invalid credentials'})
            t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id'])); c.commit(); return self.send(200,{'user':userobj(u),'token':t})
        u=self.auth()
        if not u:return
        m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not mem or mem['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            code=secrets.token_urlsafe(12); target=None
            if b.get('invited_user_id'):target=int(b['invited_user_id'])
            elif b.get('invited_username'):
                z=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone(); target=z['id'] if z else None
            maxuses=max(1,int(b.get('max_uses',1))); exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=int(b.get('expires_in_seconds',604800)))).isoformat().replace('+00:00','Z')
            c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?,?,?,?)',(code,w['id'],u['id'],target,exp,maxuses,0,0,now())); c.commit()
            return self.send(201,{'invitation':dict(c.execute('SELECT code,workspace_id,creator_id,invited_user_id,expires_at,max_uses,uses,created_at FROM invitations WHERE code=?',(code,)).fetchone())})
        m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
        if m:
            inv=c.execute('SELECT * FROM invitations WHERE code=?',(m.group(1),)).fetchone()
            if not inv or inv['revoked'] or inv['uses']>=inv['max_uses'] or (inv['expires_at'] and inv['expires_at']<now()):return self.send(404,{'error':'invalid invitation'})
            if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.send(403,{'error':'targeted invitation'})
            c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member')); c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(inv['code'],)); c.commit()
            return self.send(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone())})
        if path=='/api/workspaces':
            slug=b.get('slug',''); name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:return self.send(400,{'error':'invalid'})
            try:
                c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,name,u['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general')); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit()
            except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); return self.send(201,{'workspace':dict(w),'general_channel':dict(ch)})
        m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not mem or (b.get('is_private') and mem['role'] not in ('owner','admin')):return self.send(403,{'error':'forbidden'})
            try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b.get('name',''),int(bool(b.get('is_private'))),b.get('topic',''))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); c.commit()
            except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
            return self.send(201,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
        m=re.match(r'^/api/channels/(\d+)/join$',path)
        if m:
            ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch['id'],u['id'])); c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); return self.send(200,{'channel':dict(ch)})
        m=re.match(r'^/api/channels/(\d+)/messages$',path)
        if m:
            ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            if ch['is_archived']: return self.send(423,{'error':'channel archived'})
            body=b.get('body','')
            if not body:return self.send(400,{'error':'empty message'})
            if body.startswith('/shrug'): body=(body[6:].strip()+' ¯\\\\_(ツ)_/¯').strip()
            c.execute('INSERT OR IGNORE INTO channel_seq(channel_id,seq) VALUES(?,0)',(ch['id'],)); c.execute('UPDATE channel_seq SET seq=seq+1 WHERE channel_id=?',(ch['id'],)); eid=c.execute('SELECT seq FROM channel_seq WHERE channel_id=?',(ch['id'],)).fetchone()['seq']; c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(ch['id'],u['id'],body,b.get('parent_id'),now(),eid)); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit(); return self.send(201,{'message':msgobj(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
        m=re.match(r'^/api/messages/(\d+)/reactions$',path)
        if m:
            c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍'))); c.commit(); return self.send(200,{'reactions':msgobj(c,c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone())['reactions']})
        m=re.match(r'^/api/messages/(\d+)/pin$',path)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:return self.send(404,{'error':'not found'})
            c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(r['id'],u['id'],now())); c.commit()
            x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
            return self.send(200,{'pin':{'message_id':x['message_id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
        if path=='/api/dms':
            other=c.execute('SELECT id FROM users WHERE id=?',(b.get('user_id'),)).fetchone()
            if not other:return self.send(404,{'error':'user not found'})
            pair='dm-'+ '-'.join(map(str,sorted([u['id'],other['id']])))
            ch=c.execute('SELECT * FROM channels WHERE name=? AND is_dm=1',(pair,)).fetchone()
            if not ch:
                c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(pair,pair,u['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
                c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(wid,pair)); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
                c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id'])); c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,other['id'])); c.commit()
            else: cid=ch['id']
            return self.send(200,{'channel_id':cid})
        m=re.match(r'^/api/channels/(\d+)/read$',path)
        if m:
            return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':int(b.get('last_read_event_id',0)),'unread_count':0,'mention_count':0}})
        m=re.match(r'^/api/channels/(\d+)/leave$',path)
        if m:
            c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(m.group(1),u['id'])); c.commit()
            ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            return self.send(200,{'channel':dict(ch)}) if ch else self.send(404,{'error':'not found'})
        m=re.match(r'^/api/channels/(\d+)/(archive|unarchive)$',path)
        if m:
            ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
            if not w or w['owner_id']!=u['id']:return self.send(403,{'error':'owner required'})
            archived=1 if m.group(2)=='archive' else 0
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(archived,ch['id'])); c.commit()
            return self.send(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
        return self.send(404,{'error':'not found'})
    def do_PATCH(self):
        u=self.auth()
        if not u:return
        c=db(); b=self.body(); path=self.route().path
        if path=='/api/users/me':
            fields={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
            if fields:c.execute('UPDATE users SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',(*fields.values(),u['id']));c.commit()
            return self.send(200,{'user':userobj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
        m=re.match(r'^/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
            if not w:return self.send(404,{'error':'not found'})
            if not mem or mem['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
            name=b.get('name',w['name']); mode=b.get('join_mode',w['join_mode'])
            if mode not in ('open','invite_only'):return self.send(400,{'error':'invalid join mode'})
            c.execute('UPDATE workspaces SET name=?,join_mode=? WHERE id=?',(name,mode,w['id'])); c.commit()
            return self.send(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
        m=re.match(r'^/api/messages/(\d+)$',path)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:return self.send(404,{'error':'not found'})
            if r['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
            c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),r['id']));c.commit();return self.send(200,{'message':msgobj(c,c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())})
        return self.send(404,{'error':'not found'})
    def do_DELETE(self):
        u=self.auth()
        if not u:return
        c=db(); m=re.match(r'^/api/messages/(\d+)$',self.route().path)
        if m:c.execute('UPDATE messages SET deleted=1 WHERE id=? AND author_id=?',(m.group(1),u['id']));c.commit();return self.send(200,{'deleted':True})
        m=re.match(r'^/api/messages/(\d+)/pin$',self.route().path)
        if m:
            c.execute('DELETE FROM pins WHERE message_id=?',(m.group(1),)); c.commit(); return self.send(200,{'unpinned':True})
        m=re.match(r'^/api/messages/(\d+)/reactions/(.+)$',self.route().path)
        if m:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2)))); c.commit()
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone(); return self.send(200,{'reactions':msgobj(c,r)['reactions'] if r else []})
        return self.send(404,{'error':'not found'})
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px;box-sizing:border-box}.main{flex:1;padding:24px;max-width:800px}.msg{padding:12px;border-bottom:1px solid #eee}.time{color:#888;font-size:11px}input{padding:10px;margin:5px 0;border:1px solid #bbb;border-radius:4px}form{display:flex;gap:8px;flex-wrap:wrap}</style></head><body><div id=app><div class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger class=danger onclick=logout()>Logout</button><h3>Channels</h3><div data-testid=channel-list id=channels></div><div data-testid=dms-list></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary onclick=newChannel()>New channel</button><button data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Workspace settings</button></div><div class=main><div id=auth-modal><form data-testid=auth-form onsubmit=auth(event)><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder='display name'><button data-testid=auth-submit data-button-role=primary class=primary>Sign in / Sign up</button></form><div id=err></div><form data-testid=workspace-create-form id=workspace-create-form hidden onsubmit=createWorkspace(event)><input name=slug placeholder='workspace-slug'><input name=name placeholder='Workspace name'><button data-testid=empty-state-create-workspace data-button-role=primary class=primary>Create workspace</button></form></div><section id=chat hidden><h1 data-testid=channel-title></h1><div data-testid=channel-topic></div><button data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button><div data-testid=message-list id=messages></div><form onsubmit=send(event)><input data-testid=message-input id=message-input placeholder='Message' required><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form><div data-testid=thread-panel hidden><button data-testid=close-thread data-button-role=secondary class=secondary>Close</button><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary>Reply</button></div></section><div id=create-channel-modal hidden><form data-testid=create-channel-form onsubmit="createChannel(event)"><input name=name><input data-testid=create-channel-private type=checkbox><button data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button data-testid=create-channel-cancel data-button-role=secondary class=secondary>Cancel</button></form></div><div id=workspace-settings-modal hidden data-testid=workspace-settings-pane><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button><button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button></div><div id=channel-settings-modal hidden><h2 data-testid=channel-settings-title>Channel settings</h2><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary>Save</button><button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><button data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button><div data-testid=channel-members-list></div></div><div id=auth-modal-extra hidden><form data-testid=join-workspace-form><input data-testid=join-workspace-input><button data-testid=join-workspace-submit data-button-role=primary class=primary>Join</button></form><div data-testid=join-workspace-error></div></div></div></div><script>
let token=localStorage.getItem('huddle.token'),ws,cur;const api=(p,o={})=>fetch(p,{...o,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token}}).then(r=>r.json());
async function auth(e){e.preventDefault();let b=Object.fromEntries(new FormData(e.target));let r=await api('/api/auth/login',{method:'POST',body:JSON.stringify(b)});if(r.error)r=await api('/api/auth/register',{method:'POST',body:JSON.stringify(b)});if(r.token){token=r.token;localStorage.setItem('huddle.token',token);boot()}else document.getElementById('err').textContent=r.error||'Unable to sign in'}
async function boot(){let me=await api('/api/auth/me');if(me.error)return;document.querySelector('[data-testid=current-user]').textContent=me.user.display_name||me.user.username;document.getElementById('auth-modal').hidden=true;document.getElementById('chat').hidden=false;let x=await api('/api/workspaces');if(!x.workspaces?.length){document.getElementById('workspace-create-form').hidden=false;return}let w=x.workspaces[0],d=await api('/api/workspaces/'+w.slug);channels.innerHTML=d.channels.map(c=>`<div data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name} onclick="opench(${c.id},'${c.name}')"># ${c.name}</div>`).join('');if(d.channels[0])opench(d.channels[0].id,d.channels[0].name)}
async function createWorkspace(e){e.preventDefault();let b=Object.fromEntries(new FormData(e.target));let r=await api('/api/workspaces',{method:'POST',body:JSON.stringify(b)});if(r.workspace){e.target.hidden=true;boot()}else document.getElementById('err').textContent=r.error||'Unable to create workspace'}
async function opench(id,name){cur=id;document.querySelector('[data-testid=channel-title]').textContent='# '+name;let x=await api('/api/channels/'+id+'/messages');messages.innerHTML=x.messages.reverse().map(render).join('')}
function render(m){return `<div class=msg data-testid=message><b>${m.author.display_name||m.author.username}</b> <span class=time>${m.created_at}</span><div data-testid=message-body>${m.body}</div><button data-testid=open-thread-btn onclick="thread(${m.id})">Replies (${m.reply_count})</button><button data-testid=reaction-button onclick="togglePicker(${m.id})">👍</button><span id="rx-${m.id}"></span><div data-testid=emoji-picker id="picker-${m.id}" hidden><button data-testid=emoji-option onclick="react(${m.id},'👍')">👍</button><button data-testid=emoji-option onclick="react(${m.id},'🎉')">🎉</button><button data-testid=emoji-option onclick="react(${m.id},'❤️')">❤️</button></div></div>`}
async function send(e){e.preventDefault();let i=document.getElementById('message-input');let r=await api('/api/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});if(r.message){messages.innerHTML+=render(r.message);i.value=''}}
function togglePicker(id){document.getElementById('picker-'+id).hidden=false}
async function react(id,emoji='👍'){let r=await api('/api/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji})});document.getElementById('picker-'+id).hidden=true;opench(cur,document.querySelector('[data-testid=channel-title]').textContent.slice(2))}
async function thread(id){let r=await api('/api/messages/'+id+'/replies');let p=document.querySelector('[data-testid=thread-panel]');p.hidden=false;p.dataset.parent=id;p.innerHTML='<button data-testid=close-thread data-button-role=secondary class=secondary onclick="this.parentNode.hidden=true">Close</button><h3>Thread</h3><div>'+r.replies.map(x=>'<div class=msg>'+x.body+'</div>').join('')+'</div><form onsubmit="reply(event)"><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary>Reply</button></form>'}
async function reply(e){e.preventDefault();let p=document.querySelector('[data-testid=thread-panel]'),i=p.querySelector('input');await api('/api/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:p.dataset.parent})});thread(p.dataset.parent)}
async function createChannel(e){e.preventDefault();let b=Object.fromEntries(new FormData(e.target));b.is_private=!!e.target.querySelector('[data-testid=create-channel-private]')?.checked;let slug=document.querySelector('[data-testid=channel-title]').textContent.slice(2);let ws=await api('/api/workspaces');let w=ws.workspaces[0];let r=await api('/api/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:b.name,is_private:b.is_private})});if(r.channel){e.target.parentNode.hidden=true;boot()}else document.getElementById('err').textContent=r.error||'Unable to create channel'}
function logout(){localStorage.removeItem('huddle.token');location.reload()}function newChannel(){document.getElementById('create-channel-modal').hidden=false}
if(token)boot();
</script></body></html>'''

class IRCClient:
    def __init__(self,conn,addr):
        self.conn=conn; self.addr=addr; self.buf=b''; self.token=None; self.user=None; self.nick=None; self.channels=set(); self.alive=True
    def send(self,line):
        try:self.conn.sendall((line+'\r\n').encode())
        except:self.alive=False
    def run(self):
        self.send(':huddle NOTICE AUTH :PASS <token> is required')
        while self.alive:
            try:
                data=self.conn.recv(4096)
                if not data: break
                self.buf+=data
                while b'\n' in self.buf:
                    raw,self.buf=self.buf.split(b'\n',1)
                    self.handle(raw.decode(errors='ignore').strip('\r'))
            except: break
        self.alive=False
        try:self.conn.close()
        except: pass
    def handle(self,line):
        if not line:return
        parts=line.split(' :',1); head=parts[0].split(); trailing=parts[1] if len(parts)>1 else ''
        cmd=head[0].upper() if head else ''
        args=head[1:]
        if cmd=='PASS':
            self.token=args[0] if args else ''
            if not token_user('Bearer '+self.token): self.send(':huddle 464 * :Password incorrect')
            return
        if cmd=='NICK':
            n=args[0] if args else ''
            with IRC_LOCK:
                if any(x.nick==n and x.alive for x in IRC_CLIENTS if x is not self):
                    self.send(':huddle 433 * '+n+' :Nickname is already in use'); return
            self.nick=n; self.try_register(); return
        if cmd=='USER':
            self.user=args[0] if args else 'irc'; self.try_register(); return
        if cmd=='PING':
            self.send(':'+ (args[0] if args else 'huddle')+' PONG huddle'); return
        if cmd=='QUIT':
            self.alive=False; return
        if not self.user or not self.nick:return
        if cmd=='JOIN':
            for name in args:
                self.join(name)
        elif cmd=='NAMES':
            for name in args:self.names(name)
        elif cmd=='PRIVMSG' and args:
            self.privmsg(args[0],trailing)
        elif cmd=='WHO':
            self.send(':huddle 315 '+self.nick+' '+(args[0] if args else '*')+' :End of WHO list')
        elif cmd=='LIST':
            self.send(':huddle 323 '+self.nick+' :End of LIST')
        elif cmd=='TOPIC':
            self.send(':huddle 331 '+self.nick+' '+(args[0] if args else '*')+' :No topic is set')
        elif cmd=='MODE':
            self.send(':huddle 324 '+self.nick+' '+(args[0] if args else '*')+' +nt')
        else:
            self.send(':huddle 421 '+self.nick+' '+cmd+' :Unknown command')
    def try_register(self):
        if self.nick and self.user and token_user('Bearer '+(self.token or '')):
            for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1.0 oiwsz biklmnop'),('005','CHANTYPES=# NETWORK=Huddle :are supported by this server'),('422','MOTD File is missing')]:
                self.send(':huddle '+code+' '+self.nick+' :'+text)
    def parsed_channel(self,name):
        if not name.startswith('#') or '/' not in name:return None
        slug,chname=name[1:].split('/',1); c=db()
        return c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,chname)).fetchone()
    def join(self,name):
        ch=self.parsed_channel(name)
        if not ch:self.send(':huddle 403 '+self.nick+' '+name+' :No such channel'); return
        u=token_user('Bearer '+self.token); c=db(); c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch['id'],u['id'])); c.commit()
        self.channels.add(ch['id']); self.send(':'+self.nick+'!irc@localhost JOIN '+name); self.names(name)
    def names(self,name):
        ch=self.parsed_channel(name)
        if not ch:return
        c=db(); rows=c.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall()
        self.send(':huddle 353 '+self.nick+' = '+name+' :'+ ' '.join(x['username'] for x in rows))
        self.send(':huddle 366 '+self.nick+' '+name+' :End of NAMES list')
    def privmsg(self,name,text):
        ch=self.parsed_channel(name)
        if not ch:return self.send(':huddle 403 '+self.nick+' '+name+' :No such channel')
        u=token_user('Bearer '+self.token); c=db()
        if not text:return
        c.execute('INSERT OR IGNORE INTO channel_seq(channel_id,seq) VALUES(?,0)',(ch['id'],)); c.execute('UPDATE channel_seq SET seq=seq+1 WHERE channel_id=?',(ch['id'],)); eid=c.execute('SELECT seq FROM channel_seq WHERE channel_id=?',(ch['id'],)).fetchone()['seq']
        c.execute('INSERT INTO messages(channel_id,author_id,body,created_at,event_id) VALUES(?,?,?,?,?)',(ch['id'],u['id'],text,now(),eid)); c.commit()
        with IRC_LOCK:
            for x in IRC_CLIENTS:
                if x.alive and ch['id'] in x.channels:x.send(':'+self.nick+'!irc@localhost PRIVMSG '+name+' :'+text)
def irc_server():
    import socket
    s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('0.0.0.0',6667)); s.listen()
    while True:
        conn,addr=s.accept(); x=IRCClient(conn,addr)
        with IRC_LOCK: IRC_CLIENTS.append(x)
        threading.Thread(target=x.run,daemon=True).start()
IRC_LOCK=threading.RLock(); IRC_CLIENTS=[]

if __name__=='__main__':
    port=int(os.environ.get('PORT','8000'))
    if port==6667: irc_server()
    else: ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()

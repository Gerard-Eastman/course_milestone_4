import sqlite3, json, base64, datetime, os, re, secrets, hashlib
from aiohttp import web
DB_PATH='/app/data/huddle.db'
class AppError(Exception):
    def __init__(self,status,msg): self.status=status; self.msg=msg
def fail(status,msg): raise AppError(status,msg)
def db():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB_PATH,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=10000')
    return c
def tx(c):
    class C:
        def __enter__(s): c.execute('BEGIN IMMEDIATE'); return c
        def __exit__(s,t,v,b):
            c.execute('ROLLBACK' if t else 'COMMIT')
    return C()
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
async def parse_body(r):
    if not r.content_length: return {}
    try: x=await r.json()
    except Exception: fail(400,'invalid JSON')
    if not isinstance(x,dict): fail(400,'body must be object')
    return x
def user_obj(r):
    if not r:return None
    return {k:(r[k] if r[k] is not None else '') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def user_by_id(c,i): return c.execute('SELECT * FROM users WHERE id=?',(i,)).fetchone()
def ws_obj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'topic':r['topic'] or '','is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def role_of(c,w,u):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone()
    return r['role'] if r else None
def can_access(c,ch,u):
    r=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone()
    return bool(r)
def head(c,ch):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone(); return r['n']
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(x,name):
    if not x:return None
    try:
        y=json.loads(base64.urlsafe_b64decode(x+'='*((4-len(x)%4)%4)))
        if y[0]!=name or not is_int(y[1]): raise ValueError()
        return y[1]
    except: fail(400,'invalid cursor')
def file_obj(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(x) for x in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,))]
def message_obj(c,r):
    a=user_by_id(c,r['author_id'])
    reactions=[]
    for z in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)):
        item=next((x for x in reactions if x['emoji']==z['emoji']),None)
        if item is None:
            item={'emoji':z['emoji'],'count':0,'user_ids':[]}; reactions.append(item)
        item['count']+=1; item['user_ids'].append(z['user_id'])
    mids=[x['user_id'] for x in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],))]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files_of(c,r['id']),'reactions':reactions,'mentions':mids}
def redis_publish(message):
    try:
        import socket
        b=message.encode()
        frame=b'*3\r\n$7\r\nPUBLISH\r\n$6\r\nhuddle\r\n$'+str(len(b)).encode()+b'\r\n'+b+b'\r\n'
        z=socket.create_connection(('127.0.0.1',6379),timeout=.15); z.sendall(frame); z.close()
    except Exception: pass
def emit(c,ch,kind,fields):
    eid=head(c,ch)+1; p={'type':kind,'event_id':eid,'channel_id':ch}; p.update(fields)
    payload=json.dumps(p)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(ch,eid,kind,payload))
    redis_publish(str(os.getenv('NODE_ID','0')))
    return eid,p
def resolve_mentions(c,ch,author,body):
    cr=get_channel(c,ch); out=[]
    for mt in re.finditer(r'@([A-Za-z0-9_-]+)',body):
        if mt.start()>0 and (body[mt.start()-1].isalnum() or body[mt.start()-1] in '_@'): continue
        if mt.end()<len(body) and (body[mt.end()].isalnum() or body[mt.end()] in '_@-'): continue
        if mt.start()>0 and (body[mt.start()-1].isalnum() or body[mt.start()-1] in '_@'): continue
        if mt.end()<len(body) and (body[mt.end()].isalnum() or body[mt.end()] in '_@-'): continue
        tok=mt.group(1); ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(cr['workspace_id'],tok)).fetchone()
        if g:
            ids=[x['user_id'] for x in c.execute('SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=? ORDER BY gm.rowid',(g['id'],ch))]
        else:
            name=tok.split('-',1)[0]
            if name=='channel':
                ids=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(ch,))]
            elif name=='here':
                ids=[x['user_id'] for x in c.execute('SELECT DISTINCT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? ORDER BY cm.rowid',(ch,))]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
                ids=[u['id']] if u else []
        for uid in ids:
            if uid!=author and role_of(c,cr['workspace_id'],uid) and uid not in out: out.append(uid)
    return out

def auth_user(c,token):
    r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
    return r

def is_ch_member(c,ch,u):
    return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone())

def get_channel(c,i):
    r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
    if not r: fail(404,'unknown channel')
    return r
def get_ws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'unknown workspace')
    return r
def is_ch_member(c,ch,u):
    return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone())
def can_access(c,ch,u):
    r=get_channel(c,ch)
    return is_ch_member(c,ch,u) or (not r['is_private'] and not r['is_dm'] and role_of(c,r['workspace_id'],u) in ('owner','admin','member'))
def need_access(c,ch,u):
    if not can_access(c,ch,u): fail(403,'forbidden')

def read_state(c,u,ch):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u,ch)).fetchone()
    last=r['last_read_event_id'] if r else 0
    unread=c.execute('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(ch,last)).fetchone()['n']
    mention=c.execute('SELECT COUNT(DISTINCT m.id) n FROM messages m JOIN mentions x ON x.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND m.event_id>? AND x.user_id=?',(ch,last,u)).fetchone()['n']
    return {'channel_id':ch,'last_read_event_id':last,'unread_count':unread,'mention_count':mention}

def emit_global(c,frame):
    eid=head(c,0)+1
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type','user.updated'),json.dumps(frame)))
    return eid,frame

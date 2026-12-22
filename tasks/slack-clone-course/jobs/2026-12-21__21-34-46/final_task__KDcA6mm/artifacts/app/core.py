import sqlite3, os, json, base64, hashlib, secrets, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
ON_COMMIT=[]
_EMITTED=set()
def db():
    c=sqlite3.connect(DB, timeout=10, isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA busy_timeout=10000')
    return c
def tx(c):
    class T:
        def __enter__(self):
            c.execute('BEGIN IMMEDIATE')
            _EMITTED.discard(id(c))
            return c
        def __exit__(self,t,v,b):
            if t:
                c.execute('ROLLBACK')
                _EMITTED.discard(id(c))
            else:
                c.execute('COMMIT')
                if id(c) in _EMITTED:
                    _EMITTED.discard(id(c))
                    for fn in list(ON_COMMIT):
                        try: fn()
                        except Exception: pass
    return T()
def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:23]+'Z'
def fail(status,msg): raise ValueError(status,msg)
def parse_body(raw):
    if not raw: return {}
    try: x=json.loads(raw)
    except Exception: fail(400,'invalid json')
    if not isinstance(x,dict): fail(400,'object required')
    return x
def is_int(x): return isinstance(x,int) and not isinstance(x,bool)
def as_id(x): return int(x) if (is_int(x) or isinstance(x,str) and x.isdigit()) else None
def user_obj(r):
    return {k:(r[k] if r[k] is not None else '') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws_obj(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode'],'created_at':r['created_at']}
def channel_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def role_of(c,w,u):
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone()
    return r['role'] if r else None
def can_access(c,ch,u):
    r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
    if not r: return False
    if r['is_dm']:
        return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone())
    if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone(): return True
    role=role_of(c,r['workspace_id'],u)
    return bool(role in ('owner','admin','member') and not r['is_private'])
def need_access(c,ch,u):
    if not can_access(c,ch,u): fail(403,'forbidden')
def is_ch_member(c,ch,u):
    return bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone())
def get_channel(c,ch):
    r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
    if not r: fail(404,'not found')
    return r
def get_ws(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'not found')
    return r

def head(c,ch):
    r=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(ch,)).fetchone(); return r['n']
def emit(c,ch,kind,fields):
    eid=head(c,ch)+1
    p={'type':kind,'event_id':eid,'channel_id':ch}; p.update(fields)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(ch,eid,kind,json.dumps(p)))
    _EMITTED.add(id(c))
    for fn in list(ON_COMMIT):
        try: fn()
        except Exception: pass
    return p
def enc_cursor(name,last):
    return base64.urlsafe_b64encode(json.dumps([name,last]).encode()).decode().rstrip('=')
def dec_cursor(cur,name):
    if not cur:return None
    try:
        x=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
        if x[0]!=name: raise Exception()
        return int(x[1])
    except Exception: fail(400,'invalid cursor')
def file_obj(r):
    return {'id':int(r['id']),'uploader_id':int(r['uploader_id']),'filename':r['filename'],'content_type':r['content_type'],'size':int(r['size']),'created_at':r['created_at']}
def files_of(c,mid):
    return [file_obj(r) for r in c.execute('SELECT * FROM files WHERE message_id=? ORDER BY pos',(mid,)).fetchall()]
def message_obj(c,r):
    a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rows=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()
    rs=[]
    for x in rows:
        z=next((q for q in rs if q['emoji']==x['emoji']),None)
        if z: z['user_ids'].append(x['user_id']); z['count']+=1
        else: rs.append({'emoji':x['emoji'],'count':1,'user_ids':[x['user_id']]})
    files=files_of(c,r['id'])
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(a),'body':'' if r['deleted'] else r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':rs,'mentions':[int(x['user_id']) for x in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],)) if int(x['user_id']) != int(r['author_id'])]}
def read_state(c,u,ch):
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u,ch)).fetchone()
    last=int(r[0]) if r else 0
    unread=c.execute('SELECT COUNT(*) FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(ch,last)).fetchone()[0]
    mention=c.execute('SELECT COUNT(*) FROM messages WHERE channel_id=? AND deleted=0 AND author_id!=? AND event_id>? AND id IN (SELECT message_id FROM mentions WHERE user_id=?)',(ch,u,last,u)).fetchone()[0]
    return {'channel_id':int(ch),'last_read_event_id':last,'unread_count':unread,'mention_count':mention}

def resolve_mentions(c,body,author,ch,w=None):
    import re
    if hasattr(ch,'__getitem__') and not isinstance(ch,int):
        cid=ch['id']; wid=ch['workspace_id']
    else:
        cid=int(ch); wid=w
    out=[]
    pattern=re.compile(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])')
    for token in pattern.findall(body):
        ids=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(wid,token)).fetchone()
        if g:
            ids=[x[0] for x in c.execute('SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=? ORDER BY gm.rowid',(g[0],cid))]
        else:
            name=token.split('-',1)[0]
            if name=='channel':
                ids=[x[0] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(cid,))]
            elif name=='here':
                ids=[x[0] for x in c.execute('SELECT cm.user_id FROM channel_members cm JOIN presence p ON p.user_id=cm.user_id WHERE cm.channel_id=? GROUP BY cm.user_id ORDER BY cm.rowid',(cid,))]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
                if u and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,u[0])).fetchone():
                    ids=[u[0]]
        for uid in ids:
            if int(uid)!=int(author) and uid not in out: out.append(uid)
    return out

def can_reach(c,ch,u):
    if can_access(c,ch['id'],u): return True
    if ch['is_dm'] or ch['is_private']: return False
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    return bool(w and w['join_mode']=='open' and role_of(c,w['id'],u) is None)
def can_read_file(c,f,u):
    if f['uploader_id']==u: return True
    if f['message_id'] is None: return False
    m=c.execute('SELECT * FROM messages WHERE id=?',(f['message_id'],)).fetchone()
    return bool(m and not m['deleted'] and can_access(c,m['channel_id'],u))
def scrub_events(c,m):
    import json
    rows=c.execute('SELECT seq,payload FROM events WHERE channel_id=? AND event_id>=?',(m['channel_id'],m['event_id'] or 0)).fetchall()
    for row in rows:
        frame=json.loads(row['payload'])
        if frame.get('message',{}).get('id')==m['id']:
            frame['message']['body']=''
            frame['message']['files']=[]
            c.execute('UPDATE events SET payload=? WHERE seq=?',(json.dumps(frame),row['seq']))
def emit_global(c,frame):
    import json
    eid=head(c,0)+1
    frame=dict(frame)
    c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)',(0,eid,frame.get('type','user.updated'),json.dumps(frame)))
    return frame

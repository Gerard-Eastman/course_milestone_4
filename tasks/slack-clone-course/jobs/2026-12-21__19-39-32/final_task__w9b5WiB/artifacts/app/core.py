import sqlite3, os, json, hashlib, secrets, base64
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB,timeout=10,isolation_level=None); c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000'); c.execute('PRAGMA journal_mode=WAL'); return c
def init():
    c=db(); c.executescript(open('/app/schema.sql').read()); c.close()
def fail(s,m): raise ValueError(str(s)+':'+m)
async def body(r):
    raw=await r.read()
    if not raw: return {}
    try: x=json.loads(raw); return x if isinstance(x,dict) else fail(400,'invalid body')
    except ValueError: fail(400,'invalid body')
def user_obj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws_obj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def ch_obj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg_obj(c,r):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rx=c.execute('select emoji,count(*) n,min(rowid) first from reactions where message_id=? group by emoji order by first',(r['id'],)).fetchall()
    reaction_items=[]
    for x in rx:
        ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(r['id'],x['emoji'])).fetchall()]
        if ids: reaction_items.append({'emoji':x['emoji'],'count':len(ids),'user_ids':ids})
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']} for f in c.execute('select * from files where message_id=? order by pos',(r['id'],)).fetchall()],'reactions':reaction_items,'mentions':[z['user_id'] for z in c.execute('select user_id from mentions where message_id=? order by rowid',(r['id'],)).fetchall()]}
def token_user(c,t):
    if not t:return None
    x=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
    return x
def get_token(r):
    h=r.headers.get('Authorization','')
    return h[7:] if h.lower().startswith('bearer ') and len(h)>7 else r.query.get('token')
def require(r):
    u=token_user(r.app['db'],get_token(r))
    if not u: fail(401,'unauthorized')
    return u

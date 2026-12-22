import os, re, json, asyncio, hashlib, secrets, traceback
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from aiohttp import web, WSMsgType
from core import *
NODE=int(os.getenv('NODE_ID','0')); PORT=int(os.getenv('PORT','8000'))
app=web.Application(client_max_size=67108864); app['db']=db()
def out(x,status=200): return web.json_response(x,status=status)
@web.middleware
async def mw(request, handler):
    try:
        if request.path=='/api/health': return await handler(request)
        if request.path.startswith('/api/auth/register') or request.path.startswith('/api/auth/login'): return await handler(request)
        if request.path.startswith('/api/') and not request.path.startswith('/api/ws'): request['user']=require(request)
        return await handler(request)
    except ValueError as e:
        q=str(e).split(':',1); return out({'error':q[1] if len(q)>1 else str(e)},int(q[0]) if q[0].isdigit() else 400)
    except web.HTTPException as e: return out({'error':e.reason},e.status)
    except Exception as e:
        traceback.print_exc(); return out({'error':'internal: '+repr(e)},500)
app.middlewares.append(mw)
async def health(r): return out({'status':'ok','node_id':NODE})
async def register(r):
    b=await body(r); un=b.get('username'); pw=b.get('password')
    if not isinstance(un,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',un) or not isinstance(pw,str) or len(pw)<8: fail(400,'invalid credentials')
    c=app['db']; salt=secrets.token_bytes(16); ph=hashlib.pbkdf2_hmac('sha256',pw.encode(),salt,100000)
    try: c.execute('insert into users(username,display_name,password_salt,password_hash) values(?,?,?,?)',(un,b.get('display_name') if isinstance(b.get('display_name'),str) else un,salt,ph))
    except: fail(409,'username exists')
    u=c.execute('select * from users where username=?',(un,)).fetchone(); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,u['id']))
    return out({'user':user_obj(u),'token':t},201)
async def login(r):
    b=await body(r)
    if not isinstance(b.get('username'),str) or not isinstance(b.get('password'),str): fail(400,'invalid credentials')
    c=app['db']; u=c.execute('select * from users where username=?',(b['username'],)).fetchone()
    if not u or hashlib.pbkdf2_hmac('sha256',b['password'].encode(),u['password_salt'],100000)!=u['password_hash']: fail(401,'invalid credentials')
    t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,u['id'])); return out({'user':user_obj(u),'token':t})
async def me(r): return out({'user':user_obj(r['user'])})
async def profile(r):
    if r.match_info.get('id','me')!='me':
        u=app['db'].execute('select * from users where id=?',(int(r.match_info['id']),)).fetchone()
        if not u: raise web.HTTPNotFound()
        return out({'user':user_obj(u)})
    b=await body(r); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    if 'timezone' in b and (not isinstance(b['timezone'],str) or not 1<=len(b['timezone'])<=64): fail(400,'invalid timezone')
    if 'timezone' in b:
        try: ZoneInfo(b['timezone'])
        except Exception: fail(400,'invalid timezone')
    checks={'display_name':(1,80),'status_text':(0,100),'status_emoji':(0,64),'avatar_url':(0,500)}
    for k,(lo,hi) in checks.items():
        if k in b and (not isinstance(b[k],str) or not lo<=len(b[k])<=hi or (k=='display_name' and not b[k].strip())): fail(400,'invalid profile')
    if b: app['db'].execute('update users set '+','.join(k+'=?' for k in allowed if k in b)+' where id=?',tuple(b[k] for k in allowed if k in b)+(r['user']['id'],))
    return out({'user':user_obj(app['db'].execute('select * from users where id=?',(r['user']['id'],)).fetchone())})
async def workspaces(r):
    c=app['db']; u=r['user']
    if r.method=='GET':
        rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return out({'workspaces':[ws_obj(x) for x in rows]})
    b=await body(r); slug=b.get('slug'); name=b.get('name'); jm=b.get('join_mode') or 'open'
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip() or jm not in ('open','invite_only'): fail(400,'invalid workspace')
    try: c.execute('insert into workspaces(slug,name,owner_id,join_mode,created_at) values(?,?,?,?,?)',(slug,name,u['id'],jm,now()))
    except: fail(409,'duplicate workspace')
    w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); c.execute('insert into members values(?,?,?,?)',(w['id'],u['id'],'owner',now())); c.execute('insert into channels(workspace_id,name,created_by,created_at) values(?,?,?,?)',(w['id'],'general',u['id'],now())); ch=c.execute('select * from channels where workspace_id=? and name=?',(w['id'],'general')).fetchone(); c.execute('insert into channel_members values(?,?,?)',(ch['id'],u['id'],now()))
    return out({'workspace':ws_obj(w),'general_channel':ch_obj(ch)},201)
def wsrow(c,slug):
    w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not w: raise web.HTTPNotFound()
    return w
def role(c,wid,uid):
    x=c.execute('select role from members where workspace_id=? and user_id=?',(wid,uid)).fetchone()
    return x['role'] if x else None
def member_item(c,wid,uid):
    m=c.execute('select m.*,u.* from members m join users u on u.id=m.user_id where m.workspace_id=? and m.user_id=?',(wid,uid)).fetchone()
    if not m: return None
    return {'user_id':m['user_id'],'role':m['role'],'username':m['username'],'display_name':m['display_name'],'user':user_obj(m)}
async def workspace(r):
    c=app['db']; w=wsrow(c,r.match_info['slug']); ro=role(c,w['id'],r['user']['id'])
    if not ro and w['join_mode']!='open': fail(403,'not a member')
    if r.method=='PATCH':
        if ro not in ('owner','admin'): fail(403,'forbidden')
        b=await body(r)
        if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()): fail(400,'invalid name')
        if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join mode')
        fs=[]; vs=[]
        for k in ('name','join_mode'):
            if k in b: fs.append(k+'=?'); vs.append(b[k])
        if fs: c.execute('update workspaces set '+','.join(fs)+' where id=?',(*vs,w['id']))
        return out({'workspace':ws_obj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
    incp=r.query.get('include_private','').lower() in ('1','true'); inca=r.query.get('include_archived','').lower() in ('1','true')
    rows=c.execute('select * from channels where workspace_id=? order by id asc',(w['id'],)).fetchall(); visible=[]
    for x in rows:
        if x['is_dm'] or (x['is_archived'] and not inca): continue
        if x['is_private']:
            if ro in ('owner','admin') and incp or c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],r['user']['id'])).fetchone(): visible.append(x)
        else: visible.append(x)
    states=[]
    for x in visible:
        q=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(r['user']['id'],x['id'])).fetchone()
        last=q['last_read_event_id'] if q else 0
        unread=c.execute('select count(*) from messages where channel_id=? and deleted=0 and event_id>?',(x['id'],last)).fetchone()[0]
        mention=c.execute('select count(distinct m.id) from messages m join mentions mm on mm.message_id=m.id where m.channel_id=? and m.deleted=0 and m.event_id>? and mm.user_id=?',(x['id'],last,r['user']['id'])).fetchone()[0]
        states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mention})
    return out({'workspace':ws_obj(w),'channels':[ch_obj(x) for x in visible],'read_state':states})
async def ws_members(r):
    c=app['db']; w=wsrow(c,r.match_info['slug'])
    if not role(c,w['id'],r['user']['id']): fail(403,'not a member')
    return out({'members':[member_item(c,w['id'],x['user_id']) for x in c.execute('select user_id from members where workspace_id=? order by user_id',(w['id'],))]})
async def patch_member(r):
    c=app['db']; w=wsrow(c,r.match_info['slug']); actor=role(c,w['id'],r['user']['id'])
    if actor not in ('owner','admin'): fail(403,'forbidden')
    b=await body(r); nr=b.get('role')
    if nr not in ('admin','member','guest'): fail(400,'invalid role')
    uid=int(r.match_info['user_id']); target=role(c,w['id'],uid)
    if not target: raise web.HTTPNotFound()
    if uid==w['owner_id']: fail(403,'forbidden')
    if actor=='admin' and target=='admin' and uid!=r['user']['id']: fail(403,'forbidden')
    c.execute('update members set role=? where workspace_id=? and user_id=?',(nr,w['id'],uid))
    return out({'member':member_item(c,w['id'],uid)})
def inv_obj(x):
    return {'code':x['code'],'workspace_id':x['workspace_id'],'max_uses':x['max_uses'],'uses':x['uses'],'expires_at':x['expires_at'],'invited_user_id':x['invited_user_id'],'created_by':x['created_by'],'created_at':x['created_at']}
async def transfer(r):
    c=app['db']; w=wsrow(c,r.match_info['slug'])
    if r['user']['id']!=w['owner_id']: fail(403,'forbidden')
    b=await body(r); uid=b.get('new_owner_id')
    if isinstance(uid,bool) or not isinstance(uid,(int,str)) or (isinstance(uid,str) and not uid.isdigit()): fail(400,'invalid owner')
    uid=int(uid); x=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
    if not x or x['role']!='admin': fail(400,'target must be admin')
    c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],r['user']['id']))
    c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],uid))
    c.execute('update workspaces set owner_id=? where id=?',(uid,w['id']))
    return out({'workspace':ws_obj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone()),'member':member_item(c,w['id'],uid)})
async def invitations(r):
    c=app['db']; w=wsrow(c,r.match_info['slug']); ro=role(c,w['id'],r['user']['id'])
    if ro not in ('owner','admin'): fail(403,'forbidden')
    if r.method=='GET':
        rows=c.execute("select * from invitations where workspace_id=? and revoked=0 and uses<max_uses and (expires_at is null or expires_at>?)",(w['id'],now())).fetchall()
        return out({'invitations':[inv_obj(x) for x in rows]})
    b=await body(r); mi=b.get('max_uses'); ex=b.get('expires_in_seconds')
    if mi is not None and (isinstance(mi,bool) or not isinstance(mi,int) or mi<1): fail(400,'invalid max uses')
    if ex is not None and (isinstance(ex,bool) or not isinstance(ex,int)): fail(400,'invalid expiry')
    uid=b.get('invited_user_id'); un=b.get('invited_username')
    if uid is not None and (isinstance(uid,bool) or not isinstance(uid,(int,str)) or (isinstance(uid,str) and not uid.isdigit())): fail(400,'invalid user')
    u1=None
    if uid is not None:
        u1=c.execute('select * from users where id=?',(int(uid),)).fetchone()
        if not u1: raise web.HTTPNotFound()
    if un is not None:
        if not isinstance(un,str): fail(400,'invalid username')
        u2=c.execute('select * from users where username=?',(un,)).fetchone()
        if not u2: raise web.HTTPNotFound()
        if u1 and u1['id']!=u2['id']: fail(400,'different users')
        u1=u2
    created=now(); expires=None
    if ex is not None: expires=(datetime.now(timezone.utc)+timedelta(seconds=ex)).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8); maxu=1 if u1 else (mi or 1)
    c.execute('insert into invitations values(?,?,?,?,?,?,?,?,?)',(code,w['id'],r['user']['id'],u1['id'] if u1 else None,maxu,0,expires,0,created))
    return out({'invitation':inv_obj(c.execute('select * from invitations where code=?',(code,)).fetchone())},201)
async def revoke(r):
    c=app['db']; w=wsrow(c,r.match_info['slug']); ro=role(c,w['id'],r['user']['id'])
    if ro not in ('owner','admin'): fail(403,'forbidden')
    x=c.execute('select code from invitations where code=? and workspace_id=?',(r.match_info['code'],w['id'])).fetchone()
    if not x: raise web.HTTPNotFound()
    c.execute('update invitations set revoked=1 where code=? and workspace_id=?',(r.match_info['code'],w['id']))
    return out({'deleted':True})
async def accept(r):
    c=app['db']; code=r.match_info['code']; x=c.execute('select * from invitations where code=?',(code,)).fetchone()
    if not x or x['revoked'] or x['uses']>=x['max_uses'] or (x['expires_at'] and datetime.now(timezone.utc) >= datetime.fromisoformat(x['expires_at'].replace('Z','+00:00'))): raise web.HTTPNotFound()
    if x['invited_user_id'] and x['invited_user_id']!=r['user']['id']: fail(403,'targeted invitation')
    w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone(); existing=role(c,w['id'],r['user']['id'])
    if existing: return out({'workspace':ws_obj(w),'member':member_item(c,w['id'],r['user']['id'])})
    c.execute('update invitations set uses=uses+1 where code=? and uses<max_uses',(code,))
    if c.execute('select changes()').fetchone()[0]!=1: raise web.HTTPNotFound()
    c.execute('insert into members values(?,?,?,?)',(w['id'],r['user']['id'],'member',now()))
    return out({'workspace':ws_obj(w),'member':member_item(c,w['id'],r['user']['id'])})
async def channels(r):
    c=app['db']; w=wsrow(c,r.match_info['slug']); ro=role(c,w['id'],r['user']['id'])
    if ro not in ('owner','admin','member'): fail(403,'forbidden')
    b=await body(r); n=b.get('name'); private=b.get('is_private',False)
    if private is None: private=False
    if private and ro not in ('owner','admin'): fail(403,'forbidden')
    if not isinstance(n,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',n) or not isinstance(private,bool): fail(400,'invalid channel')
    topic=b.get('topic','')
    if topic is None: topic=''
    if not isinstance(topic,str) or len(topic)>250: fail(400,'invalid topic')
    try:c.execute('insert into channels(workspace_id,name,is_private,topic,created_by,created_at) values(?,?,?,?,?,?)',(w['id'],n,int(private),topic,r['user']['id'],now()))
    except:fail(409,'duplicate channel')
    x=c.execute('select * from channels where workspace_id=? and name=?',(w['id'],n)).fetchone(); c.execute('insert or ignore into channel_members values(?,?,?)',(x['id'],r['user']['id'],now())); return out({'channel':ch_obj(x)},201)
async def join(r):
    c=app['db']; x=c.execute('select * from channels where id=?',(int(r.match_info['id']),)).fetchone()
    if not x: raise web.HTTPNotFound()
    if x['is_archived']: fail(423,'archived channel')
    cm=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],r['user']['id'])).fetchone()
    if x['is_dm']:
        if not cm: fail(403,'forbidden')
        return out({'channel':ch_obj(x)})
    w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
    ro=role(c,w['id'],r['user']['id'])
    if x['is_private']:
        if cm: return out({'channel':ch_obj(x)})
        fail(403,'private channel')
    if not ro:
        if w['join_mode']!='open': fail(403,'invite required')
        c.execute('insert into members values(?,?,?,?)',(w['id'],r['user']['id'],'member',now()))
        ro='member'
    if ro=='guest': fail(403,'forbidden')
    c.execute('insert or ignore into channel_members values(?,?,?)',(x['id'],r['user']['id'],now()))
    return out({'channel':ch_obj(x)})
def channel_for(c,cid):
    x=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not x: raise web.HTTPNotFound()
    return x
def channel_access(c,x,uid):
    return bool(c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],uid)).fetchone() or (not x['is_private'] and role(c,x['workspace_id'],uid) in ('owner','admin','member')))
async def patch_channel(r):
    c=app['db']; x=channel_for(c,int(r.match_info['id']))
    if x['is_archived']: fail(423,'archived channel')
    w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
    if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],r['user']['id'])).fetchone() and w['owner_id']!=r['user']['id']: fail(403,'forbidden')
    b=await body(r)
    if 'topic' in b and (b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250): fail(400,'invalid topic')
    if 'topic' in b: c.execute('update channels set topic=? where id=?',(b['topic'],x['id']))
    return out({'channel':ch_obj(channel_for(c,x['id']))})
async def leave(r):
    c=app['db']; x=channel_for(c,int(r.match_info['id']))
    c.execute('delete from channel_members where channel_id=? and user_id=?',(x['id'],r['user']['id']))
    return out({'channel':ch_obj(x)})
async def channel_members(r):
    c=app['db']; x=channel_for(c,int(r.match_info['id']))
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=? order by u.id',(x['id'],)).fetchall()
    return out({'members':[user_obj(z) for z in rows]})
async def archive_channel(r):
    c=app['db']; x=channel_for(c,int(r.match_info['id'])); w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
    if w['owner_id']!=r['user']['id']: fail(403,'forbidden')
    archived=1 if r.match_info['action']=='archive' else 0
    c.execute('update channels set is_archived=? where id=?',(archived,x['id']))
    return out({'channel':ch_obj(channel_for(c,x['id']))})
def cursor(kind,last):
    return __import__('base64').urlsafe_b64encode(json.dumps({'kind':kind,'id':last},separators=(',',':')).encode()).decode().rstrip('=')
def decode_cursor(raw,kind):
    if not raw: return None
    try:
        x=json.loads(__import__('base64').urlsafe_b64decode(raw+'='*((4-len(raw)%4)%4)))
        if x.get('kind')!=kind or not isinstance(x.get('id'),int) or x['id']<=0: raise ValueError()
        return x['id']
    except: fail(400,'invalid cursor')
def page_args(r,kind):
    raw=r.query.get('limit','')
    if raw=='': lim=50
    elif not raw.isdigit() or not 1<=int(raw)<=200: fail(400,'invalid limit')
    else: lim=int(raw)
    return lim,decode_cursor(r.query.get('cursor'),kind)
def resolve_ids(c,channel_id,author_id,text):
    x=channel_for(c,channel_id); ids=[]
    if not isinstance(text,str): return ids
    members=[z['user_id'] for z in c.execute('select user_id from channel_members where channel_id=? order by rowid',(channel_id,)).fetchall()]
    workspace_users={z['id'] for z in c.execute('select u.id from users u join members m on m.user_id=u.id where m.workspace_id=?',(x['workspace_id'],)).fetchall()}
    groups={z['handle']:z['id'] for z in c.execute('select handle,id from groups where workspace_id=?',(x['workspace_id'],)).fetchall()} if x['workspace_id'] else {}
    for m in _re.finditer(r"(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])",text):
        token=m.group(1); found=[]
        if token in groups:
            found=[z['user_id'] for z in c.execute('select user_id from group_members where group_id=? order by rowid',(groups[token],)).fetchall() if z['user_id'] in members]
        else:
            name=token.split('-',1)[0]
            if name=='channel': found=members[:]
            elif name=='here':
                found=[z['user_id'] for z in c.execute('select user_id from channel_members where channel_id=? order by rowid',(channel_id,)).fetchall() if c.execute('select 1 from presence where user_id=?',(z['user_id'],)).fetchone()]
            else:
                z=c.execute('select id from users where username=?',(name,)).fetchone()
                if z and z['id'] in workspace_users: found=[z['id']]
        for uid in found:
            if uid!=author_id and uid not in ids: ids.append(uid)
    return ids
def reactions(c,mid):
    out=[]
    for x in c.execute('select emoji from reactions where message_id=? group by emoji order by min(rowid)',(mid,)):
        ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(mid,x['emoji']))]
        if ids: out.append({'emoji':x['emoji'],'count':len(ids),'user_ids':ids})
    return out
async def messages(r):
    c=app['db']; cid=int(r.match_info['id']); x=channel_for(c,cid)
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    if r.method=='GET':
        lim,last=page_args(r,'messages'); q='select * from messages where channel_id=? and deleted=0 and parent_id is null'
        args=[cid]
        if last: q+=' and id<?'; args.append(last)
        q+=' order by id desc limit ?'; args.append(lim+1)
        rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
        return out({'messages':[msg_obj(c,z) for z in rows],'next_cursor':cursor('messages',rows[-1]['id']) if more and rows else None})
    b=await body(r); text=b.get('body')
    if not isinstance(text,str) or not text.strip(): fail(400,'empty message')
    if text.startswith('/') and not text.startswith('//'):
        if len(text)<2 or text[1].isspace(): fail(400,'unknown command')
        parts=text[1:].split(None,1); cmd=parts[0] if parts else ''; arg=parts[1].strip() if len(parts)>1 else ''
        if cmd=='topic':
            if x['is_archived']: fail(423,'archived channel')
            if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,r['user']['id'])).fetchone() and c.execute('select owner_id from workspaces where id=?',(x['workspace_id'],)).fetchone()['owner_id']!=r['user']['id']: fail(403,'forbidden')
            if len(arg)>250: fail(400,'invalid topic')
            c.execute('update channels set topic=? where id=?',(arg,cid))
            emit_event(c,cid,'channel.updated',{'channel':ch_obj(channel_for(c,cid))})
            return out({'message':None,'channel':ch_obj(channel_for(c,cid))},201)
        if cmd=='invite':
            if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,r['user']['id'])).fetchone(): fail(403,'forbidden')
            if not _re.fullmatch(r'@[A-Za-z0-9_]+',arg): fail(400,'invalid invite')
            iu=c.execute('select * from users where username=?',(arg[1:],)).fetchone()
            if not iu or not c.execute('select 1 from members where workspace_id=? and user_id=?',(x['workspace_id'],iu['id'])).fetchone(): fail(400,'invalid invite')
            added=not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,iu['id'])).fetchone()
            if added:
                c.execute('insert into channel_members values(?,?,?)',(cid,iu['id'],now()))
                emit_event(c,cid,'member.joined',{'user_id':iu['id'],'user':user_obj(iu)})
            return out({'message':None,'invited_user':user_obj(iu),'channel':ch_obj(channel_for(c,cid))},201)
        if cmd in ('archive','unarchive'):
            w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
            if not w or w['owner_id']!=r['user']['id']: fail(403,'forbidden')
            want=1 if cmd=='archive' else 0
            if want and x['is_archived']: fail(423,'archived channel')
            if bool(x['is_archived'])!=bool(want):
                c.execute('update channels set is_archived=? where id=?',(want,cid))
                emit_event(c,cid,'channel.archived' if want else 'channel.unarchived',{'channel':ch_obj(channel_for(c,cid))})
            return out({'message':None,'channel':ch_obj(channel_for(c,cid))},201)
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
        if cmd=='me' and not arg: fail(400,'empty command')
        if cmd=='shrug': text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
    if x['is_archived']: fail(423,'archived channel')
    file_ids=b.get('file_ids')
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list) or len(set(map(str,file_ids)))!=len(file_ids): fail(400,'invalid file')
    checked=[]
    for fid in file_ids:
        if isinstance(fid,bool) or not isinstance(fid,(int,str)) or (isinstance(fid,str) and not fid.isdigit()): fail(400,'invalid file')
        fx=c.execute('select * from files where id=?',(int(fid),)).fetchone()
        if not fx or fx['uploader_id']!=r['user']['id'] or fx['message_id'] is not None: fail(400,'invalid file')
        checked.append(fx['id'])
    parent=b.get('parent_id')
    if parent is not None:
        if isinstance(parent,bool) or not isinstance(parent,(int,str)) or (isinstance(parent,str) and not parent.isdigit()): fail(400,'invalid parent')
        parent=int(parent); pr=c.execute('select * from messages where id=?',(parent,)).fetchone()
        if not pr or pr['deleted']: raise web.HTTPNotFound()
        if pr['channel_id']!=cid: fail(400,'parent channel mismatch')
    eid=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0]
    c.execute('insert into messages(channel_id,author_id,body,parent_id,event_id,created_at) values(?,?,?,?,?,?)',(cid,r['user']['id'],text,parent,eid,now()))
    z=c.execute('select * from messages where id=last_insert_rowid()').fetchone()
    for pos,fid in enumerate(checked): c.execute('update files set message_id=?,pos=? where id=?',(z['id'],pos,fid))
    for uid in resolve_ids(c,cid,r['user']['id'],text): c.execute('insert into mentions(message_id,user_id) values(?,?)',(z['id'],uid))
    emit_event(c,cid,'message.reply' if parent is not None else 'message.created',{'message':msg_obj(c,z),**({'parent_id':parent} if parent is not None else {})})
    return out({'message':msg_obj(c,z)},201)
async def replies(r):
    c=app['db']; pid=int(r.match_info['id']); parent=c.execute('select * from messages where id=?',(pid,)).fetchone()
    if not parent or parent['deleted']: raise web.HTTPNotFound()
    x=channel_for(c,parent['channel_id'])
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    lim,last=page_args(r,'replies'); q='select * from messages where parent_id=? and deleted=0'; args=[pid]
    if last: q+=' and id>?'; args.append(last)
    q+=' order by id asc limit ?'; args.append(lim+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    return out({'replies':[msg_obj(c,z) for z in rows],'next_cursor':cursor('replies',rows[-1]['id']) if more and rows else None})
async def message(r):
    c=app['db']; z=c.execute('select * from messages where id=?',(int(r.match_info['id']),)).fetchone()
    if not z: raise web.HTTPNotFound()
    if z['deleted']:
        if r.method=='PATCH': fail(409,'deleted message')
        return out({'deleted':True})
    x=channel_for(c,z['channel_id'])
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    if x['is_archived']: fail(423,'archived channel')
    if r.method=='PATCH':
        b=await body(r); text=b.get('body')
        if z['author_id']!=r['user']['id']: fail(403,'forbidden')
        if not isinstance(text,str) or not text.strip(): fail(400,'empty message')
        c.execute('update messages set body=?,edited_at=? where id=?',(text,now(),z['id']))
        c.execute('delete from mentions where message_id=?',(z['id'],))
        for uid in resolve_ids(c,z['channel_id'],z['author_id'],text): c.execute('insert into mentions(message_id,user_id) values(?,?)',(z['id'],uid))
        updated=c.execute('select * from messages where id=?',(z['id'],)).fetchone()
        emit_event(c,x['id'],'message.updated',{'message':msg_obj(c,updated)})
        return out({'message':msg_obj(c,updated)})
    if z['author_id']!=r['user']['id'] and c.execute('select owner_id from workspaces where id=?',(x['workspace_id'],)).fetchone()['owner_id']!=r['user']['id']: fail(403,'forbidden')
    c.execute('update messages set deleted=1,body=? where id=?',('',z['id']))
    emit_event(c,x['id'],'message.deleted',{'message_id':z['id'],'parent_id':z['parent_id'],'message':{'id':z['id'],'channel_id':x['id'],'parent_id':z['parent_id']}})
    return out({'deleted':True})
def emit_event(c,channel_id,kind,fields):
    eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(channel_id,)).fetchone()[0]
    payload={'type':kind,'event_id':eid,'channel_id':channel_id}; payload.update(fields)
    c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(channel_id,eid,kind,json.dumps(payload)))
    return eid
async def add_reaction(r):
    c=app['db']; z=c.execute('select * from messages where id=?',(int(r.match_info['id']),)).fetchone()
    if not z or z['deleted']: raise web.HTTPNotFound()
    x=channel_for(c,z['channel_id'])
    if x['is_archived']: fail(423,'archived channel')
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    b=await body(r); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
    c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(z['id'],r['user']['id'],emoji))
    if c.execute('select changes()').fetchone()[0]:
        emit_event(c,x['id'],'reaction.added',{'message_id':z['id'],'emoji':emoji,'user_id':r['user']['id'],'reactions':reactions(c,z['id'])})
    return out({'reactions':reactions(c,z['id'])})
async def remove_reaction(r):
    c=app['db']; z=c.execute('select * from messages where id=?',(int(r.match_info['id']),)).fetchone()
    if not z or z['deleted']: raise web.HTTPNotFound()
    x=channel_for(c,z['channel_id'])
    if x['is_archived']: fail(423,'archived channel')
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(z['id'],r['user']['id'],r.match_info['emoji']))
    if c.execute('select changes()').fetchone()[0]:
        emit_event(c,x['id'],'reaction.removed',{'message_id':z['id'],'emoji':r.match_info['emoji'],'user_id':r['user']['id'],'reactions':reactions(c,z['id'])})
    return out({'reactions':reactions(c,z['id'])})
def group_obj(c,x):
    return {'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':[z['user_id'] for z in c.execute('select user_id from group_members where group_id=? order by rowid',(x['id'],)).fetchall()]}
def valid_group_users(c,wid,vals):
    if vals is None: return []
    if not isinstance(vals,list): fail(400,'invalid user_ids')
    out=[]
    for v in vals:
        if isinstance(v,bool) or not isinstance(v,(int,str)) or (isinstance(v,str) and not v.isdigit()): fail(400,'invalid user_ids')
        uid=int(v)
        if not role(c,wid,uid): fail(400,'invalid user_ids')
        if uid not in out: out.append(uid)
    return out
async def groups_api(r):
    c=app['db']; w=wsrow(c,r.match_info['slug']); ro=role(c,w['id'],r['user']['id'])
    if not ro: fail(403,'forbidden')
    handle=r.match_info.get('handle')
    if r.method=='GET':
        return out({'groups':[group_obj(c,x) for x in c.execute('select * from groups where workspace_id=? order by id',(w['id'],)).fetchall()]})
    if r.method=='DELETE':
        x=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],handle)).fetchone()
        if not x: return out({'deleted':True})
        if x['created_by']!=r['user']['id'] and w['owner_id']!=r['user']['id']: fail(403,'forbidden')
        c.execute('delete from group_members where group_id=?',(x['id'],)); c.execute('delete from groups where id=?',(x['id'],)); return out({'deleted':True})
    b=await body(r)
    if r.method=='POST':
        h=b.get('handle')
        if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): fail(400,'invalid handle')
        if c.execute('select 1 from groups where workspace_id=? and handle=?',(w['id'],h)).fetchone(): fail(409,'duplicate handle')
        name=b['name'] if 'name' in b and b['name'] is not None else h
        if not isinstance(name,str) or not name.strip() or len(name)>80: fail(400,'invalid name')
        ids=valid_group_users(c,w['id'],b.get('user_ids'))
        c.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],h,name,r['user']['id'],now()))
        gid=c.execute('select last_insert_rowid()').fetchone()[0]
        for uid in ids: c.execute('insert into group_members values(?,?)',(gid,uid))
        return out({'group':group_obj(c,c.execute('select * from groups where id=?',(gid,)).fetchone())},201)
    x=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],handle)).fetchone()
    if not x: raise web.HTTPNotFound()
    if x['created_by']!=r['user']['id'] and w['owner_id']!=r['user']['id']: fail(403,'forbidden')
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80: fail(400,'invalid name')
        c.execute('update groups set name=? where id=?',(b['name'],x['id']))
    if 'user_ids' in b:
        ids=valid_group_users(c,w['id'],b['user_ids']); c.execute('delete from group_members where group_id=?',(x['id'],))
        for uid in ids: c.execute('insert into group_members values(?,?)',(x['id'],uid))
    return out({'group':group_obj(c,c.execute('select * from groups where id=?',(x['id'],)).fetchone())})
async def dms(r):
    c=app['db']; b=await body(r); uid=b.get('user_id')
    if isinstance(uid,bool) or not isinstance(uid,(int,str)) or (isinstance(uid,str) and not uid.isdigit()): fail(400,'invalid user_id')
    uid=int(uid)
    if uid==r['user']['id']: fail(400,'self dm')
    if not c.execute('select id from users where id=?',(uid,)).fetchone(): raise web.HTTPNotFound()
    lo,hi=sorted((r['user']['id'],uid)); name=f'dm:{lo}:{hi}'
    z=c.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
    if z: return out({'channel_id':z['id']})
    shared=c.execute('select min(m1.workspace_id) x from members m1 join members m2 on m1.workspace_id=m2.workspace_id where m1.user_id=? and m2.user_id=?',(r['user']['id'],uid)).fetchone()['x'] or 0
    t=now(); c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,created_by,created_at) values(?,?,?,?,?,?,?)',(shared,name,1,1,'',r['user']['id'],t))
    cid=c.execute('select last_insert_rowid()').fetchone()[0]
    c.execute('insert into channel_members values(?,?,?)',(cid,r['user']['id'],t)); c.execute('insert into channel_members values(?,?,?)',(cid,uid,t))
    return out({'channel_id':cid})
async def upload_file(r):
    if not r.content_type.startswith('multipart/form-data'): fail(400,'multipart required')
    data=await r.post(); f=data.get('file')
    if not hasattr(f,'filename'): fail(400,'file required')
    raw=f.file.read()
    if len(raw)>10485760: fail(413,'file too large')
    c=app['db']; ct=f.content_type or 'application/octet-stream'; t=now()
    c.execute('insert into files(uploader_id,filename,content_type,size,created_at) values(?,?,?,?,?)',(r['user']['id'],f.filename,ct,len(raw),t))
    fid=c.execute('select last_insert_rowid()').fetchone()[0]
    os.makedirs('/app/data/files',exist_ok=True); open('/app/data/files/'+str(fid),'wb').write(raw)
    return out({'file':{'id':fid,'uploader_id':r['user']['id'],'filename':f.filename,'content_type':ct,'size':len(raw),'created_at':t}},201)
def file_allowed(c,x,uid):
    if x['uploader_id']==uid: return True
    if x['message_id'] is None: return False
    m=c.execute('select * from messages where id=?',(x['message_id'],)).fetchone()
    return bool(m and channel_access(c,channel_for(c,m['channel_id']),uid))
async def get_file(r):
    c=app['db']; x=c.execute('select * from files where id=?',(int(r.match_info['id']),)).fetchone()
    if not x: raise web.HTTPNotFound()
    if not file_allowed(c,x,r['user']['id']): fail(403,'forbidden')
    return out({'file':{'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']}})
async def download_file(r):
    c=app['db']; x=c.execute('select * from files where id=?',(int(r.match_info['id']),)).fetchone()
    if not x: raise web.HTTPNotFound()
    if not file_allowed(c,x,r['user']['id']): fail(403,'forbidden')
    fn=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in x['filename'])
    return web.Response(body=open('/app/data/files/'+str(x['id']),'rb').read(),headers={'Content-Type':x['content_type'],'Content-Disposition':f'attachment; filename="{fn}"'})
async def ws_handler(r):
    if not token_user(app['db'],get_token(r)): return out({'error':'unauthorized'},401)
    ws=web.WebSocketResponse()
    conn_id=f'{NODE}:{id(ws)}'; wu=token_user(app['db'],get_token(r))
    app['db'].execute('insert or replace into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,wu['id'],NODE))
    await ws.prepare(r)
    subs={}; position=app['db'].execute('select coalesce(max(seq),0) from events').fetchone()[0]
    async def pump():
        nonlocal position
        while not ws.closed:
            rows=app['db'].execute('select seq,channel_id,event_id,payload from events where seq>? order by seq',(position,)).fetchall()
            for z in rows:
                position=z['seq']
                if z['channel_id'] in subs and z['event_id']>subs[z['channel_id']]:
                    try: await ws.send_str(z['payload']); subs[z['channel_id']]=z['event_id']
                    except: return
            await asyncio.sleep(.05)
    task=asyncio.create_task(pump())
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            try: d=json.loads(msg.data)
            except Exception:
                await ws.send_json({'type':'error','error':'invalid JSON'})
                continue
            if not isinstance(d,dict):
                await ws.send_json({'type':'error','error':'invalid frame'})
                continue
            cid=d.get('channel_id')
            if d.get('type') not in ('subscribe','resume'):
                await ws.send_json({'type':'error','error':'unknown type'})
                continue
            if d.get('type') in ('subscribe','resume') and (not isinstance(cid,(int,str)) or not str(cid).isdigit()):
                await ws.send_json({'type':'error','error':'channel_id required'})
                continue
            if d.get('type') in ('subscribe','resume') and isinstance(cid,(int,str)) and str(cid).isdigit():
                cid=int(cid)
                cx=app['db'].execute('select * from channels where id=?',(cid,)).fetchone()
                uid=token_user(app['db'],get_token(r))['id']
                allowed=bool(cx and ((not cx['is_private'] and not cx['is_dm']) or channel_access(app['db'],cx,uid)))
                if not allowed:
                    await ws.send_json({'type':'error','error':'forbidden','channel_id':cid})
                    continue
            if d.get('type')=='subscribe':
                if isinstance(cid,(int,str)) and str(cid).isdigit():
                    cid=int(cid)
                    head=app['db'].execute('select coalesce(max(event_id),0) h from events where channel_id=?',(cid,)).fetchone()['h']
                    subs[cid]=head
                    await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
            elif d.get('type')=='resume' and isinstance(cid,(int,str)) and str(cid).isdigit():
                cid=int(cid); since=d.get('since_event_id',0); subs[cid]=int(since)
                for z in app['db'].execute('select payload from events where channel_id=? and event_id>? order by event_id',(cid,since)): await ws.send_str(z['payload'])
                head=app['db'].execute('select coalesce(max(event_id),0) h from events where channel_id=?',(cid,)).fetchone()['h']
                await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
    finally:
        task.cancel(); app['db'].execute('delete from presence where conn_id=?',(conn_id,))
    return ws
async def index(r): return web.Response(text=open('/app/static/index.html').read(),content_type='text/html')
import re as _re
async def search_api(r):
    c=app['db']; q=r.query.get('q','').strip()
    if not q: fail(400,'query required')
    lim,last=page_args(r,'search'); wid=r.query.get('workspace_id')
    if wid is not None:
        if not wid.isdigit(): fail(400,'invalid workspace_id')
        if not c.execute('select 1 from members where workspace_id=? and user_id=?',(int(wid),r['user']['id'])).fetchone(): return out({'results':[],'next_cursor':None})
    rows=[]
    for z in c.execute("select m.*,ch.is_private,ch.workspace_id from messages m join channels ch on ch.id=m.channel_id where m.deleted=0 and lower(m.body) like lower(?) escape '\\' order by m.id desc",('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',)):
        if wid is not None and z['workspace_id']!=int(wid): continue
        ch=channel_for(c,z['channel_id'])
        if channel_access(c,ch,r['user']['id']) and (last is None or z['id']<last): rows.append(z)
        if len(rows)>=lim+1: break
    more=len(rows)>lim; rows=rows[:lim]
    return out({'results':[msg_obj(c,z) for z in rows],'next_cursor':cursor('search',rows[-1]['id']) if more and rows else None})
async def pin_message(r):
    c=app['db']; z=c.execute('select * from messages where id=? and deleted=0',(int(r.match_info['id']),)).fetchone()
    if not z: raise web.HTTPNotFound()
    x=channel_for(c,z['channel_id'])
    if x['is_archived']: fail(423,'archived channel')
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    old=c.execute('select * from pins where message_id=?',(z['id'],)).fetchone()
    if old: return out({'pin':{'message_id':old['message_id'],'pinned_by':old['pinned_by'],'pinned_at':old['pinned_at']}})
    t=now(); c.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(z['id'],x['id'],r['user']['id'],t))
    return out({'pin':{'message_id':z['id'],'pinned_by':r['user']['id'],'pinned_at':t}})
async def unpin_message(r):
    c=app['db']; z=c.execute('select * from messages where id=?',(int(r.match_info['id']),)).fetchone()
    if not z or z['deleted']: raise web.HTTPNotFound()
    x=channel_for(c,z['channel_id'])
    if x['is_archived']: fail(423,'archived channel')
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    c.execute('delete from pins where message_id=?',(z['id'],)); return out({'unpinned':True})
async def list_pins(r):
    c=app['db']; x=channel_for(c,int(r.match_info['id']))
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    lim,last=page_args(r,'pins'); q='select p.*,m.* from pins p join messages m on m.id=p.message_id where p.channel_id=? and m.deleted=0'; args=[x['id']]
    if last: q+=' and p.id<?'; args.append(last)
    q+=' order by p.id desc limit ?'; args.append(lim+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
    items=[]
    for z in rows:
        mr=c.execute('select * from messages where id=?',(z['message_id'],)).fetchone()
        items.append({'message':msg_obj(c,mr),'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at'],'message_id':z['message_id']})
    return out({'pins':items,'next_cursor':cursor('pins',rows[-1]['id']) if more and rows else None})
async def read_api(r):
    c=app['db']; x=channel_for(c,int(r.match_info['id']))
    if not channel_access(c,x,r['user']['id']): fail(403,'forbidden')
    row=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(r['user']['id'],x['id'])).fetchone()
    last=row['last_read_event_id'] if row else 0
    if r.method=='POST':
        b=await body(r); n=b.get('last_read_event_id')
        if isinstance(n,bool) or not isinstance(n,int) or n<0: fail(400,'invalid read state')
        if n>last:
            c.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(r['user']['id'],x['id'],n)); last=n
    rows=c.execute('select id from messages where channel_id=? and deleted=0 and event_id>?',(x['id'],last)).fetchall()
    # mentions are populated by the handler below; count conservatively from mention rows
    unread=len(rows); mention=c.execute('select count(distinct m.id) from messages m join mentions mm on mm.message_id=m.id where m.channel_id=? and m.deleted=0 and m.event_id>? and mm.user_id=?',(x['id'],last,r['user']['id'])).fetchone()[0]
    return out({'read_state':{'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mention}})

app.router.add_get('/api/health',health); app.router.add_route('*','/api/workspaces/{slug}/groups',groups_api); app.router.add_route('*','/api/workspaces/{slug}/groups/{handle}',groups_api); app.router.add_post('/api/dms',dms); app.router.add_post('/api/files',upload_file); app.router.add_get('/api/files/{id:[0-9]+}',get_file); app.router.add_get('/api/files/{id:[0-9]+}/download',download_file); app.router.add_get('/api/ws',ws_handler); app.router.add_post('/api/auth/register',register); app.router.add_post('/api/auth/login',login); app.router.add_get('/api/auth/me',me); app.router.add_get('/api/users/{id}',profile); app.router.add_patch('/api/users/me',profile)
app.router.add_route('*','/api/workspaces',workspaces); app.router.add_route('*','/api/workspaces/{slug}',workspace); app.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer); app.router.add_route('*','/api/workspaces/{slug}/invitations',invitations); app.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke); app.router.add_post('/api/invitations/{code}/accept',accept); app.router.add_get('/api/workspaces/{slug}/members',ws_members); app.router.add_patch('/api/workspaces/{slug}/members/{user_id:[0-9]+}',patch_member); app.router.add_post('/api/workspaces/{slug}/channels',channels); app.router.add_post('/api/channels/{id:[0-9]+}/join',join); app.router.add_patch('/api/channels/{id:[0-9]+}',patch_channel); app.router.add_post('/api/channels/{id:[0-9]+}/leave',leave); app.router.add_get('/api/channels/{id:[0-9]+}/members',channel_members); app.router.add_post('/api/channels/{id:[0-9]+}/{action:archive|unarchive}',archive_channel); app.router.add_patch('/api/channels/{id:[0-9]+}',patch_channel); app.router.add_post('/api/channels/{id:[0-9]+}/leave',leave); app.router.add_get('/api/channels/{id:[0-9]+}/members',channel_members); app.router.add_post('/api/channels/{id:[0-9]+}/{action:archive|unarchive}',archive_channel); app.router.add_route('*','/api/channels/{id:[0-9]+}/messages',messages); app.router.add_get('/api/messages/{id:[0-9]+}/replies',replies); app.router.add_post('/api/messages/{id:[0-9]+}/reactions',add_reaction); app.router.add_delete('/api/messages/{id:[0-9]+}/reactions/{emoji}',remove_reaction); app.router.add_route('*','/api/messages/{id:[0-9]+}',message); app.router.add_get('/api/search',search_api); app.router.add_get('/api/channels/{id:[0-9]+}/pins',list_pins); app.router.add_post('/api/messages/{id:[0-9]+}/pin',pin_message); app.router.add_delete('/api/messages/{id:[0-9]+}/pin',unpin_message); app.router.add_route('*','/api/channels/{id:[0-9]+}/read',read_api); app.router.add_get('/',index)
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=PORT)

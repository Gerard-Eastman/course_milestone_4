import os, re, json, secrets, hashlib, hmac, traceback, asyncio, datetime, time
from aiohttp import web
from core import *
NODE=int(os.getenv('NODE_ID','0')); PORT=int(os.getenv('PORT','8000'))
def _redis_subscriber():
    import socket
    while True:
        try:
            z=socket.create_connection(('127.0.0.1',6379),timeout=1)
            z.sendall(b'*2\r\n$9\r\nSUBSCRIBE\r\n$6\r\nhuddle\r\n')
            while z.recv(4096): pass
        except Exception:
            asyncio.run(asyncio.sleep(.5))
import threading
threading.Thread(target=_redis_subscriber,daemon=True).start()
routes=web.RouteTableDef()
def token_user(req):
    h=req.headers.get('Authorization','')
    if not h.lower().startswith('bearer '): return None
    return auth_user(db(),h[7:].strip())
@web.middleware
async def mw(req,handler):
    public=req.path in ('/','/api/health') or req.path.startswith('/static/') or req.path.startswith('/api/auth/register') or req.path.startswith('/api/auth/login')
    if not public and not req.path.startswith('/api/ws'):
        u=token_user(req)
        if not u: return web.json_response({'error':'unauthorized'},status=401)
        req['user']=u
    try:
        return await handler(req)
    except AppError as e:
        return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e:
        return web.json_response({'error':e.reason},status=e.status,content_type='application/json')
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
async def body(req):
    return await parse_body(req)
@routes.get('/api/ws')
async def ws_handler(req):
    tok=req.query.get('token','')
    if tok.lower().startswith('bearer '): tok=tok[7:].strip()
    u=auth_user(db(),tok)
    if not u: return web.json_response({'error':'unauthorized'},status=401)
    ws=web.WebSocketResponse()
    conn_id=f'{NODE}:{id(ws)}'
    pc=db(); pc.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,u['id'],NODE))
    try:
        await ws.prepare(req)
    except Exception:
        pc.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        raise
    positions={0:head(db(),0)}
    async def send_error(text,ch=None):
        x={'type':'error','error':text}
        if ch is not None: x['channel_id']=ch
        await ws.send_json(x)
    async def validate(ch):
        c=db()
        try: r=get_channel(c,ch)
        except AppError: return False
        return (not r['is_private']) or is_ch_member(c,ch,u['id'])
    async def pump():
        while not ws.closed:
            await asyncio.sleep(.05)
            c=db()
            grows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=0 AND event_id>? ORDER BY event_id',(positions.get(0,0),)).fetchall()
            for row in grows:
                await ws.send_str(row['payload'])
                positions[0]=row['event_id']
            for ch,pos in list(positions.items()):
                if ch==0: continue
                rows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,pos)).fetchall()
                for row in rows:
                    if row['event_id']>positions.get(ch,0):
                        await ws.send_str(row['payload']); positions[ch]=row['event_id']
    task=asyncio.create_task(pump())
    try:
        async for msg in ws:
            if msg.type!=web.WSMsgType.TEXT: continue
            try: x=json.loads(msg.data)
            except Exception:
                await send_error('invalid JSON'); continue
            if not isinstance(x,dict): await send_error('invalid JSON'); continue
            typ=x.get('type'); ch=as_id(x.get('channel_id'))
            if typ not in ('subscribe','resume'):
                await send_error('unknown type',ch if ch is not None else None); continue
            if ch is None:
                await send_error('invalid channel_id'); continue
            try:
                get_channel(db(),ch)
            except AppError:
                await send_error('unknown channel',ch); continue
            if not await validate(ch):
                await send_error('forbidden',ch); continue
            c=db(); h=head(c,ch)
            if typ=='subscribe':
                if ch not in positions: positions[ch]=h
                await ws.send_json({'type':'subscribed','channel_id':ch,'head_event_id':h})
            else:
                k=x.get('since_event_id')
                if not is_int(k):
                    await send_error('invalid since_event_id',ch); continue
                earliest=max(1,h-999)
                if k+1<earliest: await ws.send_json({'type':'resume.gap','channel_id':ch,'earliest_event_id':earliest})
                rows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=? AND event_id>=? ORDER BY event_id',(ch,max(earliest,k+1))).fetchall()
                positions[ch]=h
                for row in rows: await ws.send_str(row['payload'])
                await ws.send_json({'type':'resumed','channel_id':ch,'head_event_id':h})
    finally:
        task.cancel()
        cclose=db(); cclose.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
    return ws
@routes.get('/api/health')
async def health(req): return web.json_response({'status':'ok','node_id':NODE})
@routes.post('/api/auth/register')
async def register(req):
    b=await body(req); un=b.get('username'); pw=b.get('password')
    if not isinstance(un,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',un) or not isinstance(pw,str) or len(pw)<8: fail(400,'invalid registration')
    c=db()
    with tx(c):
        if c.execute('SELECT 1 FROM users WHERE username=?',(un,)).fetchone(): fail(409,'username exists')
        salt=secrets.token_bytes(16); h=hashlib.pbkdf2_hmac('sha256',pw.encode(),salt,120000)
        c.execute('INSERT INTO users(username,display_name,password_salt,password_hash) VALUES(?,?,?,?)',(un,b.get('display_name') if isinstance(b.get('display_name'),str) else un,salt,h))
        u=c.execute('SELECT * FROM users WHERE id=last_insert_rowid()').fetchone(); t=secrets.token_urlsafe(32); c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']))
    return web.json_response({'user':user_obj(u),'token':t},status=201)
@routes.post('/api/auth/login')
async def login(req):
    b=await body(req); un=b.get('username'); pw=b.get('password')
    if not isinstance(un,str) or not isinstance(pw,str): fail(400,'invalid credentials')
    c=db(); u=c.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
    if not u or not hmac.compare_digest(hashlib.pbkdf2_hmac('sha256',pw.encode(),u['password_salt'],120000),u['password_hash']): fail(401,'invalid credentials')
    t=secrets.token_urlsafe(32); c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']))
    return web.json_response({'user':user_obj(u),'token':t})
@routes.get('/api/auth/me')
async def me(req): return web.json_response({'user':user_obj(req['user'])})
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    c=db(); u=user_by_id(c,int(req.match_info['id']))
    if not u: raise web.HTTPNotFound()
    return web.json_response({'user':user_obj(u)})
@routes.patch('/api/users/me')
async def patch_me(req):
    b=await body(req); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    vals={k:v for k,v in b.items() if k in allowed}
    for k,v in vals.items():
        if not isinstance(v,str): fail(400,'invalid profile')
        if k=='display_name' and (not 1<=len(v)<=80 or not v.strip()): fail(400,'invalid display_name')
        if k=='status_text' and len(v)>100: fail(400,'invalid status_text')
        if k=='status_emoji' and len(v)>64: fail(400,'invalid status_emoji')
        if k=='avatar_url' and len(v)>500: fail(400,'invalid avatar_url')
        if k=='timezone':
            if not 1<=len(v)<=64: fail(400,'invalid timezone')
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(v)
            except Exception: fail(400,'invalid timezone')
    c=db()
    with tx(c):
        if vals:
            c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(req['user']['id'],))
        u=c.execute('SELECT * FROM users WHERE id=?',(req['user']['id'],)).fetchone()
        if 'emit_global' in globals(): emit_global(c,{'type':'user.updated','user':user_obj(u)})
    return web.json_response({'user':user_obj(u)})
@routes.post('/api/workspaces')
async def create_ws(req):
    b=await body(req); slug=b.get('slug'); name=b.get('name')
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip(): fail(400,'invalid workspace')
    jm=b.get('join_mode','open')
    if jm is None: jm='open'
    if jm not in ('open','invite_only'): fail(400,'invalid join_mode')
    c=db(); t=now()
    with tx(c):
        if c.execute('SELECT 1 FROM workspaces WHERE slug=?',(slug,)).fetchone(): fail(409,'duplicate slug')
        c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,req['user']['id'],jm,t)); w=c.execute('SELECT * FROM workspaces WHERE id=last_insert_rowid()').fetchone()
        c.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],req['user']['id'],'owner',t)); c.execute('INSERT INTO channels(workspace_id,name,created_by,created_at) VALUES(?,?,?,?)',(w['id'],'general',req['user']['id'],t)); ch=c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone(); c.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],req['user']['id'],t))
    return web.json_response({'workspace':ws_obj(w),'general_channel':channel_obj(ch)},status=201)
@routes.get('/api/workspaces')
async def list_ws(req):
    c=db(); rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(req['user']['id'],)).fetchall()
    return web.json_response({'workspaces':[ws_obj(x) for x in rows]})
@routes.get('/api/workspaces/{slug}/members')
async def ws_members(req):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    if not role_of(c,w['id'],req['user']['id']): fail(403,'not member')
    out=[]
    for x in c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)):
        u=user_obj(x); out.append({'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name'],'user':u})
    return web.json_response({'members':out})
@routes.patch('/api/workspaces/{slug}')
async def patch_ws(req):
    b=await body(req); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    r=role_of(c,w['id'],req['user']['id'])
    if r not in ('owner','admin'): fail(403,'forbidden')
    vals=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): fail(400,'invalid name')
        vals.append(('name',b['name']))
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): fail(400,'invalid join_mode')
        vals.append(('join_mode',b['join_mode']))
    if vals:
        with tx(c): c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k,v in vals)+' WHERE id=?',tuple(v for k,v in vals)+(w['id'],))
    return web.json_response({'workspace':ws_obj(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
@routes.patch('/api/workspaces/{slug}/members/{user_id:[0-9]+}')
async def patch_member(req):
    b=await body(req); role=b.get('role'); c=db()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    caller=role_of(c,w['id'],req['user']['id'])
    if caller not in ('owner','admin'): fail(403,'forbidden')
    if role not in ('admin','member','guest'): fail(400,'invalid role')
    target=as_id(req.match_info['user_id'])
    row=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not row: raise web.HTTPNotFound()
    if row['role']=='owner': fail(403,'forbidden')
    if caller=='admin' and row['role']=='admin' and target!=req['user']['id']: fail(403,'forbidden')
    with tx(c): c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
    x=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],target)).fetchone()
    u=user_obj(x)
    return web.json_response({'member':{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name'],'user':u}})
@routes.get('/api/workspaces/{slug}')
async def detail_ws(req):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    role=role_of(c,w['id'],req['user']['id'])
    if not role and w['join_mode']=='invite_only': fail(403,'forbidden')
    incp=req.query.get('include_private','').lower() in ('1','true')
    inca=req.query.get('include_archived','').lower() in ('1','true')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for x in rows:
        if x['is_dm']: continue
        if x['is_archived'] and not inca: continue
        if x['is_private'] and not is_ch_member(c,x['id'],req['user']['id']) and not (incp and role in ('owner','admin')): continue
        out.append(channel_obj(x))
    return web.json_response({'workspace':ws_obj(w),'channels':out,'read_state':[read_state(c,req['user']['id'],x['id']) for x in rows if not x['is_dm'] and (not x['is_archived'] or inca) and (not x['is_private'] or is_ch_member(c,x['id'],req['user']['id']) or (incp and role in ('owner','admin')))]})
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
    b=await body(req); name=b.get('name')
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise web.HTTPNotFound()
    role=role_of(c,w['id'],req['user']['id'])
    if not role: fail(403,'not member')
    private=b.get('is_private',False)
    if private is None: private=False
    if private is True and role not in ('owner','admin'): fail(403,'forbidden')
    if role=='guest': fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): fail(400,'invalid channel')
    if not isinstance(private,bool): fail(400,'invalid is_private')
    topic=b.get('topic','')
    if topic is None: topic=''
    if not isinstance(topic,str) or len(topic)>250: fail(400,'invalid topic')
    if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],name)).fetchone(): fail(409,'duplicate channel')
    t=now()
    with tx(c):
        c.execute('INSERT INTO channels(workspace_id,name,is_private,topic,created_by,created_at) VALUES(?,?,?,?,?,?)',(w['id'],name,int(private),topic,req['user']['id'],t)); ch=c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone(); c.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],req['user']['id'],t))
    return web.json_response({'channel':channel_obj(ch)},status=201)
@routes.post('/api/channels/{id:[0-9]+}/join')
async def join(req):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: raise web.HTTPNotFound()
    if ch['is_archived']: fail(423,'archived')
    uid=req['user']['id']
    if ch['is_private']:
        if is_ch_member(c,ch['id'],uid): return web.json_response({'channel':channel_obj(ch)})
        fail(403,'forbidden')
    role=role_of(c,ch['workspace_id'],uid)
    if not role:
        w=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if not w or w['join_mode']!='open': fail(403,'forbidden')
    if role=='guest': fail(403,'forbidden')
    t=now()
    with tx(c):
        if not role: c.execute('INSERT INTO members VALUES(?,?,?,?)',(ch['workspace_id'],uid,'member',t))
        cur=c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],uid,t))
        if cur.rowcount:
            eid,frame=emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(user_by_id(c,uid))})
    return web.json_response({'channel':channel_obj(ch)})
def _limit(req):
    x=req.query.get('limit','50')
    if x=='': x='50'
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def _page(req,kind):
    return dec_cursor(req.query.get('cursor'),kind)
def _reactions(c,mid):
    out=[]
    for r in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)):
        z=next((x for x in out if x['emoji']==r['emoji']),None)
        if not z: z={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(z)
        z['count']+=1; z['user_ids'].append(r['user_id'])
    return out
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def messages(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch['id'],req['user']['id'])
    n=_limit(req); cur=_page(req,'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[ch['id']]
    if cur is not None: q+=' AND id<?'; args.append(cur)
    rows=c.execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[message_obj(c,x) for x in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more and rows else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    c=db(); parent=get_channel(c,0) if False else c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not parent or parent['deleted']: raise web.HTTPNotFound()
    need_access(c,parent['channel_id'],req['user']['id']); n=_limit(req); cur=_page(req,'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[parent['id']]
    if cur is not None: q+=' AND id>?'; args.append(cur)
    rows=c.execute(q+' ORDER BY id ASC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[message_obj(c,x) for x in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more and rows else None})
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(req):
    c=db(); ch=get_channel(c,int(req.match_info['id']))
    b=await body(req); text=b.get('body')
    if ch['is_archived']:
        if text != '/unarchive': fail(423,'archived')
    else:
        need_access(c,ch['id'],req['user']['id'])
    if not isinstance(text,str) or not text.strip(): fail(400,'empty message')
    cmd=None; cmdtext=None
    if text.startswith('/') and not text.startswith('//'):
        rest=text[1:]
        if not rest or rest[0].isspace(): fail(400,'unknown command')
        parts=rest.split(None,1); cmd=parts[0] if parts else ''
        cmdtext=parts[1].strip() if len(parts)>1 else ''
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
        if ch['is_archived'] and cmd!='unarchive': fail(423,'archived')
        if cmd=='unarchive':
            w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
            if not w or w['owner_id']!=req['user']['id']: fail(403,'forbidden')
            with tx(c):
                if ch['is_archived']:
                    c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
                    emit(c,ch['id'],'channel.unarchived',{'channel':channel_obj(get_channel(c,ch['id']))})
            return web.json_response({'message':None,'channel':channel_obj(get_channel(c,ch['id']))},status=201)
    else:
        pass
    if cmd=='me':
        if not cmdtext: fail(400,'text required')
    elif cmd=='shrug':
        text=(cmdtext+' ' if cmdtext else '')+'¯\\_(ツ)_/¯'
    elif cmd=='topic':
        if len(cmdtext)>250: fail(400,'topic too long')
        w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if req['user']['id']!=w['owner_id'] and not is_ch_member(c,ch['id'],req['user']['id']): fail(403,'forbidden')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(cmdtext,ch['id']))
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(get_channel(c,ch['id']))})
        return web.json_response({'message':None,'channel':channel_obj(get_channel(c,ch['id']))},status=201)
    elif cmd=='archive':
        w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if req['user']['id']!=w['owner_id']: fail(403,'forbidden')
        with tx(c):
            if not ch['is_archived']:
                c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],))
                emit(c,ch['id'],'channel.archived',{'channel':channel_obj(get_channel(c,ch['id']))})
        return web.json_response({'message':None,'channel':channel_obj(get_channel(c,ch['id']))},status=201)
    elif cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',cmdtext): fail(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(cmdtext[1:],)).fetchone()
        if not u or not role_of(c,ch['workspace_id'],u['id']): fail(400,'invalid invite')
        with tx(c):
            cur=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],u['id'],now()))
            if cur.rowcount: emit(c,ch['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return web.json_response({'message':None,'invited_user':user_obj(u),'channel':channel_obj(get_channel(c,ch['id']))},status=201)
    if cmd=='me':
        text='/me '+cmdtext
    file_ids=b.get('file_ids')
    file_ids=b.get('file_ids')
    if file_ids not in (None, []):
        if not isinstance(file_ids,list) or len(set(map(str,file_ids)))!=len(file_ids): fail(400,'invalid file attachment')
        for fid in file_ids:
            if as_id(fid) is None: fail(400,'invalid file attachment')
            f=c.execute('SELECT * FROM files WHERE id=?',(as_id(fid),)).fetchone()
            if not f or f['uploader_id']!=req['user']['id'] or f['message_id'] is not None: fail(400,'invalid file attachment')
    parent=as_id(b.get('parent_id')) if b.get('parent_id') is not None else None
    if b.get('parent_id') is not None and parent is None: fail(400,'invalid parent')
    if parent is not None:
        pr=c.execute('SELECT * FROM messages WHERE id=?',(parent,)).fetchone()
        if not pr or pr['deleted']: raise web.HTTPNotFound()
        if pr['channel_id']!=ch['id']: fail(400,'parent channel mismatch')
    t=now()
    with tx(c):
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],req['user']['id'],text,parent,t))
        m=c.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone()
        for uid in resolve_mentions(c,ch['id'],req['user']['id'],text):
            c.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(m['id'],uid))
        m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
        if file_ids:
            for pos,fid in enumerate(file_ids):
                c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(m['id'],pos,as_id(fid)))
        m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
        eid,frame=emit(c,ch['id'],'message.reply' if parent is not None else 'message.created',{'message':message_obj(c,m),'parent_id':parent} if parent is not None else {'message':message_obj(c,m)})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,m['id']))
    return web.json_response({'message':message_obj(c,m)},status=201)
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit_message(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m: raise web.HTTPNotFound()
    ch=get_channel(c,m['channel_id'])
    if ch['is_archived']: fail(423,'archived')
    if m['deleted']: fail(409,'deleted')
    if m['author_id']!=req['user']['id']: fail(403,'forbidden')
    b=await body(req); text=b.get('body')
    if not isinstance(text,str) or not text.strip(): fail(400,'empty message')
    with tx(c):
        t=now(); c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(text,t,m['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(m['id'],))
        for uid in resolve_mentions(c,m['channel_id'],req['user']['id'],text):
            c.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(m['id'],uid))
        m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); emit(c,m['channel_id'],'message.updated',{'message':message_obj(c,m)})
    return web.json_response({'message':message_obj(c,m)})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete_message(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m: raise web.HTTPNotFound()
    ch=get_channel(c,m['channel_id'])
    if ch['is_archived']: fail(423,'archived')
    owner=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['owner_id']
    if m['deleted']: return web.json_response({'deleted':True})
    if m['author_id']!=req['user']['id'] and owner!=req['user']['id']: fail(403,'forbidden')
    with tx(c):
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],)); emit(c,ch['id'],'message.deleted',{'message_id':m['id'],'parent_id':m['parent_id'],'message':{'id':m['id'],'channel_id':m['channel_id'],'parent_id':m['parent_id']}})
    return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m or m['deleted']: raise web.HTTPNotFound()
    ch=get_channel(c,m['channel_id'])
    if ch['is_archived']: fail(423,'archived')
    need_access(c,ch['id'],req['user']['id']); e=(await body(req)).get('emoji')
    if not isinstance(e,str) or not e: fail(400,'invalid emoji')
    existed=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],e)).fetchone()
    if not existed:
        with tx(c):
            c.execute('INSERT INTO reactions VALUES(?,?,?)',(m['id'],req['user']['id'],e)); emit(c,ch['id'],'reaction.added',{'message_id':m['id'],'emoji':e,'user_id':req['user']['id'],'reactions':_reactions(c,m['id'])})
    return web.json_response({'reactions':_reactions(c,m['id'])})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not m or m['deleted']: raise web.HTTPNotFound()
    ch=get_channel(c,m['channel_id'])
    if ch['is_archived']: fail(423,'archived')
    need_access(c,ch['id'],req['user']['id']); e=req.match_info['emoji']
    if c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],e)).fetchone():
        with tx(c):
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],req['user']['id'],e)); emit(c,ch['id'],'reaction.removed',{'message_id':m['id'],'emoji':e,'user_id':req['user']['id'],'reactions':_reactions(c,m['id'])})
    return web.json_response({'reactions':_reactions(c,m['id'])})

@routes.patch('/api/channels/{id:[0-9]+}')
async def patch_channel(req):
    c=db(); ch=get_channel(c,int(req.match_info['id']))
    if ch['is_archived']: fail(423,'archived')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if req['user']['id']!=w['owner_id'] and not is_ch_member(c,ch['id'],req['user']['id']): fail(403,'forbidden')
    b=await body(req)
    if 'topic' in b and (b['topic'] is None or not isinstance(b['topic'],str) or len(b['topic'])>250): fail(400,'invalid topic')
    if 'topic' in b:
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(get_channel(c,ch['id']))})
    return web.json_response({'channel':channel_obj(get_channel(c,ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/leave')
async def leave_channel(req):
    c=db(); ch=get_channel(c,int(req.match_info['id']))
    with tx(c):
        cur=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],req['user']['id']))
        if cur.rowcount:
            emit(c,ch['id'],'member.left',{'user_id':req['user']['id'],'user':user_obj(user_by_id(c,req['user']['id']))})
    return web.json_response({'channel':channel_obj(ch)})
@routes.get('/api/channels/{id:[0-9]+}/members')
async def channel_members(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch['id'],req['user']['id'])
    out=[user_obj(x) for x in c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],))]
    return web.json_response({'members':out})
async def set_archive(req,val):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if req['user']['id']!=w['owner_id']: fail(403,'forbidden')
    changed=bool(ch['is_archived']) != bool(val)
    with tx(c):
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(val),ch['id']))
        if changed:
            emit(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(get_channel(c,ch['id']))})
    return web.json_response({'channel':channel_obj(get_channel(c,ch['id']))})
@routes.post('/api/channels/{id:[0-9]+}/archive')
async def archive(req): return await set_archive(req,True)
@routes.post('/api/channels/{id:[0-9]+}/unarchive')
async def unarchive(req): return await set_archive(req,False)
@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'): fail(400,'multipart required')
    form=await req.post(); part=form.get('file')
    if not isinstance(part,web.FileField) or not part.filename: fail(400,'file required')
    data=part.file.read()
    if len(data)>10485760: fail(413,'file too large')
    c=db(); t=now(); ct=part.content_type or 'application/octet-stream'
    with tx(c):
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(req['user']['id'],part.filename,ct,len(data),t))
        fid=c.execute('SELECT id FROM files WHERE id=last_insert_rowid()').fetchone()['id']
        import os
        os.makedirs('/app/data/files',exist_ok=True)
        with open('/app/data/files/'+str(fid),'wb') as f: f.write(data)
    return web.json_response({'file':file_obj(c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone())},status=201)
def file_allowed(c,f,u):
    if f['uploader_id']==u: return True
    if f['message_id'] is None: return False
    m=c.execute('SELECT channel_id FROM messages WHERE id=?',(f['message_id'],)).fetchone()
    return bool(m and can_access(c,m['channel_id'],u))
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    c=db(); f=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not f: raise web.HTTPNotFound()
    if not file_allowed(c,f,req['user']['id']): fail(403,'forbidden')
    return web.json_response({'file':file_obj(f)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    c=db(); f=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not f: raise web.HTTPNotFound()
    if not file_allowed(c,f,req['user']['id']): fail(403,'forbidden')
    safe=''.join(ch if 32<=ord(ch)<=126 and ch not in '\"\\' else '_' for ch in f['filename'])
    return web.Response(body=open('/app/data/files/'+str(f['id']),'rb').read(),headers={'Content-Type':f['content_type'],'Content-Disposition':'attachment; filename="'+safe+'"'})
@routes.post('/api/dms')
async def create_dm(req):
    b=await body(req); target=as_id(b.get('user_id'))
    if target is None or target==req['user']['id']: fail(400,'invalid user_id')
    c=db(); other=user_by_id(c,target)
    if not other: raise web.HTTPNotFound()
    low,high=sorted((req['user']['id'],target)); name=f'dm:{low}:{high}'
    with tx(c):
        old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if old: cid=old['id']
        else:
            q="SELECT MIN(a.workspace_id) wid FROM members a JOIN members b ON a.workspace_id=b.workspace_id WHERE a.user_id=? AND b.user_id=?"
            ws=c.execute(q,(req['user']['id'],target)).fetchone()['wid'] or 0
            t=now()
            c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,created_by,created_at) VALUES(?,?,?,?,?,?,?)',(ws,name,1,1,'',req['user']['id'],t))
            cid=c.execute('SELECT id FROM channels WHERE id=last_insert_rowid()').fetchone()['id']
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],t))
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,target,t))
    return web.json_response({'channel_id':cid})
def group_obj(c,r):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]}
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if not role_of(c,w['id'],req['user']['id']): fail(403,'forbidden')
    return web.json_response({'groups':[group_obj(c,x) for x in c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],))]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    b=await body(req); c=db(); w=get_ws(c,req.match_info['slug'])
    if not role_of(c,w['id'],req['user']['id']): fail(403,'forbidden')
    h=b.get('handle'); name=b.get('name')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): fail(400,'invalid handle')
    if name is None: name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80: fail(400,'invalid name')
    ids=b.get('user_ids') or []
    if not isinstance(ids,list) or any(as_id(x) is None or not role_of(c,w['id'],as_id(x)) for x in ids): fail(400,'invalid members')
    if c.execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone(): fail(409,'duplicate group')
    with tx(c):
        c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],now()))
        g=c.execute('SELECT * FROM groups WHERE id=last_insert_rowid()').fetchone()
        for uid in dict.fromkeys(map(as_id,ids)): c.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],uid))
    return web.json_response({'group':group_obj(c,g)},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    b=await body(req); c=db(); w=get_ws(c,req.match_info['slug']); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not g: raise web.HTTPNotFound()
    if req['user']['id']!=g['created_by'] and req['user']['id']!=w['owner_id']: fail(403,'forbidden')
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80): fail(400,'invalid name')
    ids=b.get('user_ids')
    if ids is not None and (not isinstance(ids,list) or any(as_id(x) is None or not role_of(c,w['id'],as_id(x)) for x in ids)): fail(400,'invalid members')
    with tx(c):
        if 'name' in b: c.execute('UPDATE groups SET name=? WHERE id=?',(b['name'],g['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
            for uid in dict.fromkeys(map(as_id,ids)): c.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],uid))
    return web.json_response({'group':group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    c=db(); w=get_ws(c,req.match_info['slug']); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if g and req['user']['id'] not in (g['created_by'],w['owner_id']): fail(403,'forbidden')
    if g:
        with tx(c): c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); c.execute('DELETE FROM groups WHERE id=?',(g['id'],))
    return web.json_response({'deleted':True})
@routes.get('/api/search')
async def search(req):
    q=req.query.get('q','').strip()
    if not q: fail(400,'query required')
    c=db(); wid=req.query.get('workspace_id')
    if wid is not None:
        wi=as_id(wid)
        if wi is None: fail(400,'invalid workspace_id')
        if not c.execute('SELECT 1 FROM workspaces WHERE id=?',(wi,)).fetchone() or not role_of(c,wi,req['user']['id']): return web.json_response({'results':[],'next_cursor':None})
    n=_limit(req); cur=dec_cursor(req.query.get('cursor'),'search') if req.query.get('cursor') else None
    rows=[]
    for x in c.execute('SELECT * FROM messages WHERE deleted=0 ORDER BY id DESC'):
        if cur and x['id']>=cur: continue
        ch=c.execute('SELECT * FROM channels WHERE id=?',(x['channel_id'],)).fetchone()
        if wid is not None and ch['workspace_id']!=wi: continue
        if can_access(c,ch['id'],req['user']['id']) and q.casefold() in x['body'].casefold(): rows.append(x)
        if len(rows)>n: break
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[message_obj(c,x) for x in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more and rows else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(req.match_info['id']),)).fetchone()
    if not m: raise web.HTTPNotFound()
    ch=get_channel(c,m['channel_id'])
    if ch['is_archived']: fail(423,'archived')
    need_access(c,ch['id'],req['user']['id'])
    x=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    if not x:
        with tx(c): c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(m['id'],ch['id'],req['user']['id'],now()))
        x=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    return web.json_response({'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    c=db(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(req.match_info['id']),)).fetchone()
    if not m: raise web.HTTPNotFound()
    ch=get_channel(c,m['channel_id'])
    if ch['is_archived']: fail(423,'archived')
    need_access(c,ch['id'],req['user']['id'])
    with tx(c): c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def pins(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch['id'],req['user']['id'])
    n=_limit(req); cur=dec_cursor(req.query.get('cursor'),'pins') if req.query.get('cursor') else None
    q='SELECT * FROM pins WHERE channel_id=?'; args=[ch['id']]
    if cur: q+=' AND id<?'; args.append(cur)
    rows=c.execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for x in rows:
        m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(x['message_id'],)).fetchone()
        if m: out.append({'message':message_obj(c,m),'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
    return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['id']) if more and rows else None})
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch['id'],req['user']['id'])
    return web.json_response({'read_state':read_state(c,req['user']['id'],ch['id'])})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch['id'],req['user']['id']); b=await body(req); n=b.get('last_read_event_id')
    if not is_int(n) or n<0: fail(400,'invalid read state')
    old=read_state(c,req['user']['id'],ch['id'])['last_read_event_id']
    if n>old:
        with tx(c): c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(req['user']['id'],ch['id'],n))
    return web.json_response({'read_state':read_state(c,req['user']['id'],ch['id'])})

@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer_ownership(req):
    b=await body(req); c=db(); w=get_ws(c,req.match_info['slug'])
    if req['user']['id']!=w['owner_id']: fail(403,'forbidden')
    nid=as_id(b.get('new_owner_id'))
    if nid is None: fail(400,'invalid owner')
    target=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],nid)).fetchone()
    if not target or target['role']!='admin': fail(400,'target must be admin')
    with tx(c):
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],w['owner_id']))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],nid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(nid,w['id']))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    x=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(w['id'],nid)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name'],'user':user_obj(x)}})
def invitation_obj(x):
    return {'code':x['code'],'workspace_id':x['workspace_id'],'max_uses':x['max_uses'],'uses':x['uses'],'expires_at':x['expires_at'],'invited_user_id':x['invited_user_id'],'created_by':x['created_by'],'created_at':x['created_at']}
@routes.post('/api/workspaces/{slug}/invitations')
async def create_invitation(req):
    b=await body(req); c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],req['user']['id']) not in ('owner','admin'): fail(403,'forbidden')
    mu=b.get('max_uses'); ex=b.get('expires_in_seconds'); iid=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    if mu is not None and (not is_int(mu) or mu<1): fail(400,'invalid max_uses')
    if ex is not None and not is_int(ex): fail(400,'invalid expiry')
    if b.get('invited_user_id') is not None and iid is None: fail(400,'invalid target')
    un=b.get('invited_username')
    if un is not None and not isinstance(un,str): fail(400,'invalid target')
    ui=c.execute('SELECT id FROM users WHERE id=?',(iid,)).fetchone() if iid is not None else None
    uu=c.execute('SELECT id FROM users WHERE username=?',(un,)).fetchone() if un is not None else None
    if iid is not None and not ui or un is not None and not uu: raise web.HTTPNotFound()
    if iid is not None and un is not None and ui['id']!=uu['id']: fail(400,'targets differ')
    iid=iid if iid is not None else (uu['id'] if uu else None); created=now(); exp=None
    if ex is not None: exp=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=ex)).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8); maxu=1 if iid is not None else (mu or 1)
    with tx(c): c.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?)',(code,w['id'],req['user']['id'],iid,maxu,exp,created))
    return web.json_response({'invitation':invitation_obj(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},status=201)
@routes.get('/api/workspaces/{slug}/invitations')
async def list_invitations(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],req['user']['id']) not in ('owner','admin'): fail(403,'forbidden')
    t=datetime.datetime.now(datetime.timezone.utc); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses',(w['id'],)).fetchall()
    rows=[x for x in rows if not x['expires_at'] or t<datetime.datetime.fromisoformat(x['expires_at'].replace('Z','+00:00'))]
    return web.json_response({'invitations':[invitation_obj(x) for x in rows]})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def revoke_invitation(req):
    c=db(); w=get_ws(c,req.match_info['slug'])
    if role_of(c,w['id'],req['user']['id']) not in ('owner','admin'): fail(403,'forbidden')
    if not c.execute('SELECT 1 FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone(): raise web.HTTPNotFound()
    with tx(c): c.execute('UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id']))
    return web.json_response({'deleted':True})
@routes.post('/api/invitations/{code}/accept')
async def accept_invitation(req):
    c=db(); x=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone(); t=datetime.datetime.now(datetime.timezone.utc)
    if not x or x['revoked'] or x['uses']>=x['max_uses'] or (x['expires_at'] and t>=datetime.datetime.fromisoformat(x['expires_at'].replace('Z','+00:00'))): raise web.HTTPNotFound()
    if x['invited_user_id'] is not None and x['invited_user_id']!=req['user']['id']: fail(403,'targeted invitation')
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone(); m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],req['user']['id'])).fetchone()
    if not m:
        with tx(c):
            if c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(x['code'],)).rowcount!=1: raise web.HTTPNotFound()
            c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(w['id'],req['user']['id'],'member',now()))
        m=c.execute('SELECT * FROM members WHERE workspace_id=? AND user_id=?',(w['id'],req['user']['id'])).fetchone()
    u=c.execute('SELECT * FROM users WHERE id=?',(req['user']['id'],)).fetchone()
    return web.json_response({'workspace':ws_obj(w),'member':{'user_id':m['user_id'],'role':m['role'],'username':u['username'],'display_name':u['display_name'],'user':user_obj(u)}})
@routes.get('/')
async def index(req):
    p='/app/static/index.html'
    if os.path.exists(p): return web.Response(text=open(p).read(),content_type='text/html')
    return web.Response(text='<html><body><h1>Huddle</h1></body></html>',content_type='text/html')
@routes.get('/static/{name}')
async def static_asset(req):
    import mimetypes
    n=req.match_info['name']
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*',n): return web.json_response({'error':'not found'},status=404)
    p='/app/static/'+n
    if not os.path.isfile(p): return web.json_response({'error':'not found'},status=404)
    ct={'.css':'text/css; charset=utf-8','.js':'application/javascript; charset=utf-8','.html':'text/html; charset=utf-8'}.get(os.path.splitext(n)[1],'application/octet-stream')
    return web.Response(body=open(p,'rb').read(),headers={'Content-Type':ct,'Cache-Control':'no-store'})

if __name__=='__main__':
    app=web.Application(middlewares=[mw],client_max_size=67108864)
    app.add_routes(routes)
    web.run_app(app,host='127.0.0.1',port=PORT)

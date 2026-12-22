import os, json, asyncio, traceback, secrets, re
import notify
from aiohttp import web, WSMsgType
from core import *
NODE=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
C=db()
ALL=set()
def j(data,status=200): return web.json_response(data,status=status)
def uid(req):
    u=req.get('user')
    if not u: raise fail(401,'unauthorized')
    return u['id']
@web.middleware
async def mw(req,handler):
    public=(req.path=='/api/health' or req.path in ('/api/auth/register','/api/auth/login'))
    if req.path.startswith('/api/') and not public and req.path!='/api/ws':
        h=req.headers.get('Authorization','')
        tok=h[7:].strip() if h.lower().startswith('bearer ') else ''
        if not tok: return j({'error':'unauthorized'},401)
        r=C.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone()
        if not r:return j({'error':'unauthorized'},401)
        req['user']=r
    try:return await handler(req)
    except Exception as e:
        if hasattr(e,'status'):return j({'error':str(e)},e.status)
        if isinstance(e,web.HTTPException):return j({'error':e.reason},e.status)
        if e.__class__.__name__=='IntegrityError': return j({'error':'conflict'},409)
        traceback.print_exc()
        return j({'error':'internal: '+repr(e)},500)
async def health(req): return j({'status':'ok','node_id':NODE})
async def register(req):
    b=parse_body(await req.read()); un=b.get('username'); pw=b.get('password')
    if not isinstance(un,str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}',un): raise fail(400,'invalid username')
    if not isinstance(pw,str) or len(pw)<8: raise fail(400,'invalid password')
    if C.execute('SELECT 1 FROM users WHERE username=?',(un,)).fetchone(): raise fail(409,'duplicate username')
    salt,h=hash_password(pw); t=secrets.token_urlsafe(24)
    with tx(C):
        C.execute('INSERT INTO users(username,display_name,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)',(un,b.get('display_name') or un,salt,h,now()))
        u=C.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
        C.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(t,u['id'],now()))
    return j({'user':user_obj(u),'token':t},201)
async def login(req):
    b=parse_body(await req.read()); un=b.get('username'); pw=b.get('password')
    if not isinstance(un,str) or not isinstance(pw,str): raise fail(400,'invalid credentials')
    r=C.execute('SELECT * FROM users WHERE username=?',(un,)).fetchone()
    if not r or not isinstance(pw,str) or hash_password(pw,r['password_salt'])[1]!=r['password_hash']: raise fail(401,'invalid credentials')
    t=secrets.token_urlsafe(24); C.execute('INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)',(t,r['id'],now()))
    return j({'user':user_obj(r),'token':t})
async def me(req): return j({'user':user_obj(req['user'])})
async def create_ws(req):
    b=parse_body(await req.read()); slug=b.get('slug'); name=b.get('name')
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name.strip(): raise fail(400,'invalid workspace')
    jm=b.get('join_mode')
    if jm not in (None,'open','invite_only'): raise fail(400,'invalid join mode')
    u=uid(req)
    with tx(C):
        C.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode,created_at) VALUES(?,?,?,?,?)',(slug,name,u,jm or 'open',now()))
        w=C.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
        C.execute('INSERT INTO members VALUES(?,?,?,?)',(w['id'],u,'owner',now()))
        C.execute('INSERT INTO channels(workspace_id,name,created_by,created_at) VALUES(?,?,?,?)',(w['id'],'general',u,now()))
        ch=C.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],'general')).fetchone()
        C.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],u,now()))
    return j({'workspace':ws_obj(w),'general_channel':channel_obj(ch)},201)
async def list_ws(req):
    rows=C.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id ASC',(uid(req),)).fetchall()
    return j({'workspaces':[ws_obj(x) for x in rows]})
async def detail_ws(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if not role_of(C,uid(req),w['id']):
        if w['join_mode']!='open': raise fail(403,'forbidden')
    cs=C.execute('SELECT * FROM channels WHERE workspace_id=? AND is_dm=0 ORDER BY id',(w['id'],)).fetchall()
    role=role_of(C,uid(req),w['id']); inc_arch=req.query.get('include_archived','').lower() in ('1','true'); inc_priv=req.query.get('include_private','').lower() in ('1','true') and role in ('owner','admin')
    cs=[x for x in cs if (inc_arch or not x['is_archived']) and (not x['is_private'] or inc_priv or C.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],uid(req))).fetchone())]
    return j({'workspace':ws_obj(w),'channels':[channel_obj(x) for x in cs],'read_state':[read_state(C,uid(req),x['id']) for x in cs]})
async def create_channel(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if not role_of(C,uid(req),w['id']): raise fail(403,'forbidden')
    b=parse_body(await req.read()); name=b.get('name')
    role=role_of(C,uid(req),w['id'])
    priv=b.get('is_private',False)
    if priv is None: priv=False
    if not isinstance(priv,bool): raise fail(400,'invalid private flag')
    if role=='guest' or (priv and role not in ('owner','admin')): raise fail(403,'forbidden')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name): raise fail(400,'invalid channel')
    topic=b.get('topic','')
    if topic is None: topic=''
    if not isinstance(topic,str) or len(topic)>250: raise fail(400,'invalid topic')
    with tx(C):
        C.execute('INSERT INTO channels(workspace_id,name,is_private,topic,created_by,created_at) VALUES(?,?,?,?,?,?)',(w['id'],name,priv,topic,uid(req),now()))
        ch=C.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],name)).fetchone()
        C.execute('INSERT INTO channel_members VALUES(?,?,?)',(ch['id'],uid(req),now()))
    return j({'channel':channel_obj(ch)},201)
async def join(req):
    ch=C.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: raise fail(404,'channel not found')
    if ch['is_archived']: raise fail(423,'channel archived')
    role=role_of(C,uid(req),ch['workspace_id'])
    in_channel=C.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid(req))).fetchone()
    if ch['is_private'] and in_channel: return j({'channel':channel_obj(ch)})
    if ch['is_private']: raise fail(403,'forbidden')
    if not role:
        w=C.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if w['join_mode']!='open' or ch['is_private']: raise fail(403,'forbidden')
        C.execute('INSERT OR IGNORE INTO members VALUES(?,?,?,?)',(ch['workspace_id'],uid(req),'member',now()))
    elif not ch['is_private'] and role not in ('owner','admin','member'): raise fail(403,'forbidden')
    ins=C.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(ch['id'],uid(req),now())).rowcount
    if ins:
        u=C.execute('SELECT * FROM users WHERE id=?',(uid(req),)).fetchone(); emit(C,ch['id'],'member.joined',{'user_id':uid(req),'user':user_obj(u)})
    return j({'channel':channel_obj(ch)})
def page_args(req,kind):
    raw=req.query.get('limit','50') or '50'
    if not raw.isdigit() or not 1<=int(raw)<=200: raise fail(400,'invalid limit')
    return int(raw),dec_cursor(req.query.get('cursor'),kind)
async def messages(req):
    ch=can_access(C,uid(req),int(req.match_info['id']))
    lim,last=page_args(req,'messages'); q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'; args=[ch['id']]
    if last is not None:q+=' AND id<?';args.append(last)
    q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1); rows=C.execute(q,args).fetchall()
    return j({'messages':[message_obj(C,x) for x in rows[:lim]],'next_cursor':enc_cursor('messages',rows[lim-1]['id']) if len(rows)>lim else None})
def command_of(body):
    if not isinstance(body,str) or not body.startswith('/') or body.startswith('//'): return None,None
    z=body[1:]; m=re.match(r'(\S+)(?:\s+(.*))?$',z,re.S)
    if not m:return '', ''
    return m.group(1), (m.group(2) or '').strip()
async def post_message(req):
    cid=int(req.match_info['id'])
    ch=C.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch: raise fail(404,'channel not found')
    raw=await req.read(); b=parse_body(raw); body=b.get('body')
    cmd,text=command_of(body)
    if cmd is not None and cmd not in ('me','shrug','topic','invite','archive','unarchive'): raise fail(400,'unknown command')
    if cmd in ('archive','unarchive') and role_of(C,uid(req),ch['workspace_id'])!='owner': raise fail(403,'forbidden')
    if ch['is_archived'] and cmd!='unarchive': raise fail(423,'channel archived')
    if not (cmd=='unarchive' and ch['is_archived']): can_access(C,uid(req),cid,True)
    if cmd=='topic':
        if len(text)>250: raise fail(400,'invalid topic')
        member=C.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid(req))).fetchone()
        if not member and role_of(C,uid(req),ch['workspace_id'])!='owner': raise fail(403,'forbidden')
        C.execute('UPDATE channels SET topic=? WHERE id=?',(text,cid))
        fresh=C.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        emit(C,cid,'channel.updated',{'channel':channel_obj(fresh)})
        return j({'message':None,'channel':channel_obj(fresh)},201)
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): raise fail(400,'invalid invite')
        u=C.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not role_of(C,u['id'],ch['workspace_id']): raise fail(400,'invalid invite')
        C.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?,?)',(cid,u['id'],now()))
        if C.execute('SELECT changes() n').fetchone()['n']:
            emit(C,cid,'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return j({'message':None,'channel':channel_obj(ch),'invited_user':user_obj(u)},201)
    if cmd in ('archive','unarchive'):
        val=cmd=='archive'; changed=bool(ch['is_archived'])!=val
        C.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(val),cid))
        fresh=C.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if changed: emit(C,cid,'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(fresh)})
        return j({'message':None,'channel':channel_obj(fresh)},201)
    if not isinstance(body,str) or not body.strip(): raise fail(400,'empty message')
    if cmd=='me' and not text: raise fail(400,'empty command')
    if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    if cmd=='me': body='/me '+text
    file_ids=b.get('file_ids')
    if file_ids is None:file_ids=[]
    if not isinstance(file_ids,list) or len({str(x) for x in file_ids})!=len(file_ids): raise fail(400,'invalid file')
    file_rows=[]
    for pos,fid in enumerate(file_ids):
        fid=as_id(fid)
        if fid is None: raise fail(400,'invalid file')
        fr=C.execute('SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,uid(req))).fetchone()
        if not fr: raise fail(400,'invalid file')
        file_rows.append((fid,pos))
    parent=b.get('parent_id')
    if parent is not None:
        parent=as_id(parent)
        if parent is None: raise fail(400,'invalid parent')
        pr=C.execute('SELECT * FROM messages WHERE id=?',(parent,)).fetchone()
        if not pr or pr['deleted']: raise fail(404,'parent not found')
        if pr['channel_id']!=cid: raise fail(400,'parent channel mismatch')
    with tx(C):
        C.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,uid(req),body,parent,now()))
        r=C.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone()
        for fid,pos in file_rows:C.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(r['id'],pos,fid))
        for mention_id in resolve_mentions(C,body,r['author_id'],cid):
            if int(mention_id)!=int(r['author_id']): C.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],mention_id))
        C.execute('DELETE FROM mentions WHERE message_id=? AND user_id=?',(r['id'],r['author_id']))
        r=C.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()
        C.execute('DELETE FROM mentions WHERE message_id=? AND user_id=?',(r['id'],r['author_id']))
        eid,p=emit(C,cid,'message.reply' if parent else 'message.created',{'message':message_obj(C,r),'parent_id':parent} if parent else {'message':message_obj(C,r)})
        C.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,r['id']))
    return j({'message':message_obj(C,r)},201)
async def replies(req):
    mid=int(req.match_info['id']); parent=C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not parent or parent['deleted']: raise fail(404,'message not found')
    can_access(C,uid(req),parent['channel_id']); lim,last=page_args(req,'replies')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id=? AND deleted=0'; args=[parent['channel_id'],mid]
    if last is not None:q+=' AND id>?';args.append(last)
    q+=' ORDER BY id ASC LIMIT ?';args.append(lim+1); rows=C.execute(q,args).fetchall()
    return j({'replies':[message_obj(C,x) for x in rows[:lim]],'next_cursor':enc_cursor('replies',rows[lim-1]['id']) if len(rows)>lim else None})
async def edit_message(req):
    mid=int(req.match_info['id']); r=C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: raise fail(404,'message not found')
    ch=can_access(C,uid(req),r['channel_id'],True)
    if r['deleted']: raise fail(409,'message deleted')
    if r['author_id']!=uid(req): raise fail(403,'forbidden')
    b=parse_body(await req.read()); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): raise fail(400,'empty message')
    C.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,now(),mid))
    C.execute('DELETE FROM mentions WHERE message_id=?',(mid,))
    for mention_id in resolve_mentions(C,body,r['author_id'],ch['id']):
        if int(mention_id)!=int(r['author_id']): C.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(mid,mention_id))
    C.execute('DELETE FROM mentions WHERE message_id=? AND user_id=?',(mid,r['author_id']))
    emit(C,ch['id'],'message.updated',{'message':message_obj(C,C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
    return j({'message':message_obj(C,C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
async def delete_message(req):
    mid=int(req.match_info['id']); r=C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: raise fail(404,'message not found')
    ch=can_access(C,uid(req),r['channel_id'],True)
    if r['author_id']!=uid(req) and role_of(C,uid(req),ch['workspace_id'])!='owner': raise fail(403,'forbidden')
    if not r['deleted']:
        C.execute('UPDATE messages SET deleted=1,body="" WHERE id=?',(mid,))
        scrub_events(C,r)
        emit(C,ch['id'],'message.deleted',{'message_id':mid,'parent_id':r['parent_id'],'message':{'id':mid,'channel_id':ch['id'],'parent_id':r['parent_id']}})
    return j({'deleted':True})
def reaction_list(mid):
    out=[]
    for x in C.execute('SELECT emoji FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(mid,)):
        us=[z['user_id'] for z in C.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(mid,x['emoji']))]
        out.append({'emoji':x['emoji'],'count':len(us),'user_ids':us})
    return out
async def add_reaction(req):
    mid=int(req.match_info['id']); r=C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: raise fail(404,'message not found')
    ch=can_access(C,uid(req),r['channel_id'],True); b=parse_body(await req.read()); e=b.get('emoji')
    if not isinstance(e,str) or not e: raise fail(400,'invalid emoji')
    inserted=C.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,uid(req),e)).rowcount
    if inserted:
        emit(C,ch['id'],'reaction.added',{'message_id':mid,'emoji':e,'user_id':uid(req),'reactions':reaction_list(mid)})
    return j({'reactions':reaction_list(mid)})
async def remove_reaction(req):
    mid=int(req.match_info['id']); r=C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: raise fail(404,'message not found')
    ch=can_access(C,uid(req),r['channel_id'],True); emoji=req.match_info['emoji']
    removed=C.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,uid(req),emoji)).rowcount
    if removed: emit(C,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':uid(req),'reactions':reaction_list(mid)})
    return j({'reactions':reaction_list(mid)})
async def ws_handler(req):
    tok=req.query.get('token','')
    r=C.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone()
    if not r:return j({'error':'unauthorized'},401)
    conn_id=f'{NODE}:{secrets.token_hex(12)}'
    C.execute('INSERT INTO presence(conn_id,user_id,node_id) VALUES(?,?,?)',(conn_id,r['id'],NODE))
    ws=web.WebSocketResponse(); await ws.prepare(req)
    ALL.add(ws)
    queue=asyncio.Queue(); positions={}; closed=False
    async def writer():
        while True:
            item=await queue.get()
            if item is None:return
            await ws.send_json(item)
    async def poller():
        while not closed:
            await asyncio.sleep(.05)
            grows=C.execute('SELECT event_id,payload FROM events WHERE channel_id=0 ORDER BY seq DESC LIMIT 1').fetchall()
            if grows:
                gf=json.loads(grows[0]['payload'])
                if not hasattr(poller,'g') or poller.g != grows[0]['event_id']:
                    poller.g=grows[0]['event_id']
                    for sock in list(ALL):
                        if sock is ws: await queue.put(gf)
            for ch,pos in list(positions.items()):
                rows=C.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,pos)).fetchall()
                for x in rows:
                    if x['event_id']>positions.get(ch,0):
                        await queue.put(json.loads(x['payload']))
                        positions[ch]=x['event_id']
    wt=asyncio.create_task(writer()); pt=asyncio.create_task(poller())
    try:
        async for msg in ws:
            if msg.type!=WSMsgType.TEXT: continue
            x={}
            try:
                x=json.loads(msg.data)
                if not isinstance(x,dict): raise ValueError('invalid frame')
                typ=x.get('type'); cid=as_id(x.get('channel_id'))
                if typ not in ('subscribe','resume') or cid is None:
                    e={'type':'error','error':'invalid request'}
                    if x.get('channel_id') is not None:e['channel_id']=x.get('channel_id')
                    await queue.put(e); continue
                ch=C.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
                if not ch: raise fail(404,'channel not found')
                if not can_reach(C,ch,r['id']): raise fail(403,'forbidden')
                h=head(C,cid)
                if typ=='subscribe':
                    if cid not in positions: positions[cid]=h
                    await queue.put({'type':'subscribed','channel_id':cid,'head_event_id':h})
                else:
                    since=x.get('since_event_id')
                    if not is_int(since): await queue.put({'type':'error','error':'invalid since_event_id','channel_id':cid}); continue
                    earliest=max(1,h-999)
                    start=since+1
                    if start<earliest:
                        await queue.put({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest}); start=earliest
                    rows=C.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>=? AND event_id<=? ORDER BY event_id',(cid,start,h)).fetchall()
                    for z in rows: await queue.put(json.loads(z['payload']))
                    positions[cid]=h
                    await queue.put({'type':'resumed','channel_id':cid,'head_event_id':h})
            except Exception as e:
                ef={'type':'error','error':str(e)}
                if isinstance(x,dict) and isinstance(x.get('channel_id'),int): ef['channel_id']=x['channel_id']
                await queue.put(ef)
    finally:
        ALL.discard(ws)
        C.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
        closed=True
        pt.cancel(); await queue.put(None); wt.cancel()
        try: await pt
        except: pass
        try: await wt
        except: pass
    return ws

async def members(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if not role_of(C,uid(req),w['id']): raise fail(403,'forbidden')
    out=[]
    for m in C.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)):
        u=user_obj(m); out.append({'user_id':u['id'],'role':m['role'],'username':u['username'],'display_name':u['display_name'],'user':u})
    return j({'members':out})
async def patch_workspace(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if role_of(C,uid(req),w['id']) not in ('owner','admin'): raise fail(403,'forbidden')
    b=parse_body(await req.read()); vals=[]
    if 'name' in b:
        if not isinstance(b['name'],str) or not b['name'].strip(): raise fail(400,'invalid name')
        vals.append(('name',b['name']))
    if 'join_mode' in b:
        if b['join_mode'] not in ('open','invite_only'): raise fail(400,'invalid join mode')
        vals.append(('join_mode',b['join_mode']))
    for k,v in vals: C.execute(f'UPDATE workspaces SET {k}=? WHERE id=?',(v,w['id']))
    return j({'workspace':ws_obj(C.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
async def patch_member(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    caller=role_of(C,uid(req),w['id'])
    if caller not in ('owner','admin'): raise fail(403,'forbidden')
    target=as_id(req.match_info['user_id'])
    b=parse_body(await req.read()); role=b.get('role')
    if role not in ('admin','member','guest'): raise fail(400,'invalid role')
    m=C.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not m: raise fail(404,'member not found')
    if target==w['owner_id']: raise fail(403,'cannot change owner')
    if caller=='admin' and m['role']=='admin' and target!=uid(req): raise fail(403,'forbidden')
    C.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
    u=C.execute('SELECT * FROM users WHERE id=?',(target,)).fetchone(); x=user_obj(u)
    return j({'member':{'user_id':target,'role':role,'username':x['username'],'display_name':x['display_name'],'user':x}})

def member_entry(wid, user_id):
    m=C.execute('SELECT m.role,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? AND m.user_id=?',(wid,user_id)).fetchone()
    if not m: return None
    u=user_obj(m)
    return {'user_id':int(user_id),'role':m['role'],'username':u['username'],'display_name':u['display_name'],'user':u}
def invitation_obj(r):
    return {'code':r['code'],'workspace_id':int(r['workspace_id']),'max_uses':int(r['max_uses']),'uses':int(r['uses']),'expires_at':r['expires_at'],'invited_user_id':int(r['invited_user_id']) if r['invited_user_id'] is not None else None,'created_by':int(r['created_by']),'created_at':r['created_at']}
async def transfer(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if uid(req)!=w['owner_id']: raise fail(403,'forbidden')
    b=parse_body(await req.read()); target=as_id(b.get('new_owner_id'))
    if not target: raise fail(400,'invalid owner')
    m=C.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not m or m['role']!='admin': raise fail(400,'target must be admin')
    with tx(C):
        C.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],w['owner_id']))
        C.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
        C.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
    nw=C.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return j({'workspace':ws_obj(nw),'member':member_entry(w['id'],target)})
async def create_inv(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if role_of(C,uid(req),w['id']) not in ('owner','admin'): raise fail(403,'forbidden')
    b=parse_body(await req.read())
    for k in ('max_uses','expires_in_seconds'):
        if k in b and b[k] is not None and (not is_int(b[k]) or (k=='max_uses' and b[k]<1)): raise fail(400,'invalid invitation')
    iid=as_id(b.get('invited_user_id')) if b.get('invited_user_id') is not None else None
    if b.get('invited_user_id') is not None and iid is None: raise fail(400,'invalid invited user')
    if b.get('invited_username') is not None and not isinstance(b['invited_username'],str): raise fail(400,'invalid invited username')
    byid=C.execute('SELECT * FROM users WHERE id=?',(iid,)).fetchone() if iid else None
    byname=C.execute('SELECT * FROM users WHERE username=?',(b.get('invited_username'),)).fetchone() if b.get('invited_username') is not None else None
    if iid and not byid or b.get('invited_username') is not None and not byname: raise fail(404,'user not found')
    if byid and byname and byid['id']!=byname['id']: raise fail(400,'different users')
    target=(byid or byname)
    created=now(); exp=None
    if b.get('expires_in_seconds') is not None:
        from datetime import datetime, timezone, timedelta
        exp=(datetime.now(timezone.utc)+timedelta(seconds=b['expires_in_seconds'])).isoformat(timespec='milliseconds').replace('+00:00','Z')
    code=secrets.token_hex(8); maximum=b.get('max_uses') or 1
    if target: maximum=1
    C.execute('INSERT INTO invitations(code,workspace_id,created_by,invited_user_id,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],uid(req),target['id'] if target else None,maximum,0,exp,created))
    r=C.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return j({'invitation':invitation_obj(r)},201)
async def list_inv(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if role_of(C,uid(req),w['id']) not in ('owner','admin'): raise fail(403,'forbidden')
    from datetime import datetime, timezone
    rows=C.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses',(w['id'],)).fetchall()
    rows=[r for r in rows if r['expires_at'] is None or datetime.fromisoformat(r['expires_at'].replace('Z','+00:00'))>datetime.now(timezone.utc)]
    return j({'invitations':[invitation_obj(r) for r in rows]})
async def revoke_inv(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if role_of(C,uid(req),w['id']) not in ('owner','admin'): raise fail(403,'forbidden')
    r=C.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r: raise fail(404,'invitation not found')
    C.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return j({'deleted':True})
async def accept_inv(req):
    code=req.match_info['code']; b=await req.read()
    r=C.execute('SELECT i.*,w.* FROM invitations i JOIN workspaces w ON w.id=i.workspace_id WHERE i.code=?',(code,)).fetchone()
    if not r: raise fail(404,'invitation not found')
    from datetime import datetime, timezone
    if r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] is not None and datetime.fromisoformat(r['expires_at'].replace('Z','+00:00'))<=datetime.now(timezone.utc)): raise fail(404,'invitation not found')
    if r['invited_user_id'] is not None and r['invited_user_id']!=uid(req): raise fail(403,'forbidden')
    existing=role_of(C,uid(req),r['workspace_id'])
    with tx(C):
        if existing:
            member=member_entry(r['workspace_id'],uid(req))
        else:
            cur=C.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(code,))
            if cur.rowcount!=1: raise fail(404,'invitation not found')
            C.execute('INSERT INTO members VALUES(?,?,?,?)',(r['workspace_id'],uid(req),'member',now()))
            member=member_entry(r['workspace_id'],uid(req))
    w=C.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
    return j({'workspace':ws_obj(w),'member':member})

async def channel_members(req):
    ch=C.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: raise fail(404,'channel not found')
    can_access(C,uid(req),ch['id'])
    rows=C.execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall()
    return j({'members':[user_obj(x) for x in rows]})
async def leave_channel(req):
    ch=C.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: raise fail(404,'channel not found')
    if not can_reach(C,ch,uid(req)): raise fail(404,'channel not found')
    removed=C.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid(req))).rowcount
    if removed:
        u=C.execute('SELECT * FROM users WHERE id=?',(uid(req),)).fetchone(); emit(C,ch['id'],'member.left',{'user_id':uid(req),'user':user_obj(u)})
    return j({'channel':channel_obj(ch)})
async def patch_channel(req):
    ch=C.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: raise fail(404,'channel not found')
    if ch['is_archived']: raise fail(423,'channel archived')
    role=role_of(C,uid(req),ch['workspace_id'])
    member=C.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid(req))).fetchone()
    if not member and not (role=='owner'): raise fail(403,'forbidden')
    b=parse_body(await req.read())
    if 'topic' in b:
        if not isinstance(b['topic'],str) or len(b['topic'])>250: raise fail(400,'invalid topic')
        C.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
    fresh=C.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    emit(C,ch['id'],'channel.updated',{'channel':channel_obj(fresh)})
    return j({'channel':channel_obj(fresh)})
async def archive_channel(req):
    ch=C.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: raise fail(404,'channel not found')
    if role_of(C,uid(req),ch['workspace_id'])!='owner': raise fail(403,'forbidden')
    changed=not ch['is_archived']; C.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],))
    fresh=C.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    if changed: emit(C,ch['id'],'channel.archived',{'channel':channel_obj(fresh)})
    return j({'channel':channel_obj(fresh)})
async def unarchive_channel(req):
    ch=C.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch: raise fail(404,'channel not found')
    if role_of(C,uid(req),ch['workspace_id'])!='owner': raise fail(403,'forbidden')
    changed=bool(ch['is_archived']); C.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
    fresh=C.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    if changed: emit(C,ch['id'],'channel.unarchived',{'channel':channel_obj(fresh)})
    return j({'channel':channel_obj(fresh)})

async def search(req):
    q=req.query.get('q','').strip()
    if not q: raise fail(400,'query required')
    wid=req.query.get('workspace_id')
    if wid is not None:
        wid=as_id(wid)
        if wid is None: raise fail(400,'invalid workspace')
        if not C.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,uid(req))).fetchone(): return j({'results':[],'next_cursor':None})
    lim,last=page_args(req,'search'); rows=[]
    for r in C.execute('SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ESCAPE "\\" ORDER BY id DESC',(f'%{q.replace(chr(92),chr(92)+chr(92)).replace("%","\\%").replace("_","\\_")}%',)):
        ch=C.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
        if wid is not None and ch['workspace_id']!=wid: continue
        try: can_access(C,uid(req),ch['id'])
        except Exception: continue
        if last is not None and r['id']>=last: continue
        rows.append(r)
        if len(rows)>=lim+1: break
    return j({'results':[message_obj(C,r) for r in rows[:lim]],'next_cursor':enc_cursor('search',rows[lim-1]['id']) if len(rows)>lim else None})
async def pin_message(req):
    mid=int(req.match_info['id']); r=C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: raise fail(404,'message not found')
    ch=can_access(C,uid(req),r['channel_id'],True)
    x=C.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    if not x:
        C.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(mid,ch['id'],uid(req),now()))
        x=C.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    return j({'pin':{'message_id':mid,'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at']}})
async def unpin_message(req):
    mid=int(req.match_info['id']); r=C.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: raise fail(404,'message not found')
    can_access(C,uid(req),r['channel_id'],True); C.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return j({'unpinned':True})
async def list_pins(req):
    ch=can_access(C,uid(req),int(req.match_info['id']))
    lim,last=page_args(req,'pins'); q='SELECT * FROM pins WHERE channel_id=?'; args=[ch['id']]
    if last is not None:q+=' AND id<?';args.append(last)
    q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1); rows=C.execute(q,args).fetchall(); out=[]
    for x in rows[:lim]:
        r=C.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(x['message_id'],)).fetchone()
        if r: out.append({'message':message_obj(C,r),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at'],'message_id':x['message_id']})
    return j({'pins':out,'next_cursor':enc_cursor('pins',rows[lim-1]['id']) if len(rows)>lim else None})
async def get_read(req):
    ch=can_access(C,uid(req),int(req.match_info['id']))
    return j({'read_state':read_state(C,uid(req),ch['id'])})
async def post_read(req):
    ch=can_access(C,uid(req),int(req.match_info['id'])); b=parse_body(await req.read()); n=b.get('last_read_event_id')
    if not is_int(n) or n<0: raise fail(400,'invalid read state')
    old=C.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid(req),ch['id'])).fetchone()
    n=max(n,old['last_read_event_id'] if old else 0)
    C.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(uid(req),ch['id'],n))
    return j({'read_state':read_state(C,uid(req),ch['id'])})

async def create_dm(req):
    b=parse_body(await req.read()); target=as_id(b.get('user_id'))
    if target is None: raise fail(400,'invalid user_id')
    me=uid(req)
    if target==me: raise fail(400,'cannot DM self')
    if not C.execute('SELECT 1 FROM users WHERE id=?',(target,)).fetchone(): raise fail(404,'user not found')
    lo,hi=sorted((me,target)); name=f'dm:{lo}:{hi}'
    with tx(C):
        existing=C.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if existing: cid=existing['id']
        else:
            shared=C.execute('SELECT MIN(a.workspace_id) wid FROM members a JOIN members b ON a.workspace_id=b.workspace_id WHERE a.user_id=? AND b.user_id=?',(me,target)).fetchone()['wid']
            wid=int(shared) if shared is not None else 0
            C.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,1,1,"",0,?,?)',(wid,name,me,now()))
            cid=C.execute('SELECT last_insert_rowid() id').fetchone()['id']
            C.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,me,now()))
            C.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,target,now()))
    return j({'channel_id':int(cid)})

async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'): raise fail(400,'multipart required')
    try: form=await req.post()
    except Exception: raise fail(400,'invalid upload')
    f=form.get('file')
    if not isinstance(f,web.FileField): raise fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: raise fail(413,'file too large')
    os.makedirs('/app/data/files',exist_ok=True)
    created=now()
    with tx(C):
        C.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(uid(req),f.filename,f.content_type or 'application/octet-stream',len(data),created))
        fid=C.execute('SELECT last_insert_rowid() id').fetchone()['id']
        with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
    r=C.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    return j({'file':file_obj(r)},201)
async def get_file(req):
    fid=as_id(req.match_info['id']); r=C.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    if not r: raise fail(404,'file not found')
    if not can_read_file(C,r,uid(req)): raise fail(403,'forbidden')
    return j({'file':file_obj(r)})
async def download_file(req):
    fid=as_id(req.match_info['id']); r=C.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    if not r: raise fail(404,'file not found')
    if not can_read_file(C,r,uid(req)): raise fail(403,'forbidden')
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    with open('/app/data/files/'+str(fid),'rb') as f: data=f.read()
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':f'attachment; filename="{name}"'})

def group_obj(r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x['user_id']) for x in C.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]}
def group_input(b,wid,allow_nonmember=False):
    h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): raise fail(400,'invalid handle')
    name=b.get('name')
    if name is None:name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80: raise fail(400,'invalid name')
    ids=b.get('user_ids')
    if ids is None: ids=[]
    if not isinstance(ids,list): raise fail(400,'invalid users')
    out=[]
    for x in ids:
        n=as_id(x)
        if n is None or (n in out and not allow_nonmember): raise fail(400,'invalid users')
        if n in out: continue
        if not C.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,n)).fetchone() and not allow_nonmember: raise fail(400,f'invalid users wid={wid} n={n}')
        if allow_nonmember and not C.execute('SELECT 1 FROM users WHERE id=?',(n,)).fetchone(): raise fail(400,'invalid users')
        out.append(n)
    return h,name,out

async def list_groups(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if not role_of(C,uid(req),w['id']): raise fail(403,'forbidden')
    return j({'groups':[group_obj(x) for x in C.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],))]})
async def create_group(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    if not role_of(C,uid(req),w['id']): raise fail(403,'forbidden')
    b=parse_body(await req.read()); h,name,ids=group_input(b,w['id'],role_of(C,uid(req),w['id']) in ('member','guest'))
    try:
        with tx(C):
            C.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,uid(req),now()))
            gid=C.execute('SELECT last_insert_rowid() id').fetchone()['id']
            for n in ids:C.execute('INSERT INTO group_members VALUES(?,?)',(gid,n))
    except Exception as e:
        if e.__class__.__name__=='IntegrityError': raise fail(409,'duplicate group')
        raise
    return j({'group':group_obj(C.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone())},201)
async def patch_group(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    g=C.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not g: raise fail(404,'group not found')
    if g['created_by']!=uid(req) and role_of(C,uid(req),w['id'])!='owner': raise fail(403,'forbidden')
    b=parse_body(await req.read())
    if 'name' in b:
        name=b['name']
        if not isinstance(name,str) or not name.strip() or len(name)>80: raise fail(400,'invalid name')
        C.execute('UPDATE groups SET name=? WHERE id=?',(name,g['id']))
    if 'user_ids' in b:
        ids=b['user_ids']
        if not isinstance(ids,list): raise fail(400,'invalid users')
        vals=[]
        for x in ids:
            n=as_id(x)
            if n is None or n in vals or not C.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],n)).fetchone(): raise fail(400,'invalid users')
            vals.append(n)
        C.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
        for n in vals:C.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],n))
    return j({'group':group_obj(C.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone())})
async def delete_group(req):
    w=C.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: raise fail(404,'workspace not found')
    g=C.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if g and g['created_by']!=uid(req) and role_of(C,uid(req),w['id'])!='owner': raise fail(403,'forbidden')
    if g:
        C.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); C.execute('DELETE FROM groups WHERE id=?',(g['id'],))
    return j({'deleted':True})

async def get_user(req):
    r=C.execute('SELECT * FROM users WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: raise fail(404,'user not found')
    return j({'user':user_obj(r)})
async def patch_me(req):
    b=parse_body(await req.read())
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    vals={}
    from zoneinfo import ZoneInfo
    limits={'display_name':80,'timezone':64,'avatar_url':500,'status_text':100,'status_emoji':64}
    for k in allowed:
        if k not in b: continue
        v=b[k]
        if not isinstance(v,str): raise fail(400,'invalid profile')
        if len(v)>limits[k] or (k=='display_name' and (not v.strip() or len(v)<1)): raise fail(400,'invalid profile')
        if k=='timezone':
            if not v or len(v)>64:
                raise fail(400,'invalid timezone')
            try: ZoneInfo(v)
            except Exception: raise fail(400,'invalid timezone')
        vals[k]=v
    for k,v in vals.items(): C.execute(f'UPDATE users SET {k}=? WHERE id=?',(v,uid(req)))
    r=C.execute('SELECT * FROM users WHERE id=?',(uid(req),)).fetchone()
    frame={'type':'user.updated','user':user_obj(r)}
    eid=head(C,0)+1
    C.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(0,?,?,?)',(eid,'user.updated',json.dumps(frame)))
    return j({'user':user_obj(r)})

async def startup(app):
    notify.start(lambda: None)
    ON_COMMIT.append(lambda: notify.publish())
app=web.Application(client_max_size=67108864,middlewares=[mw]); app.on_startup.append(startup)
app.add_routes([web.get('/api/health',health),web.post('/api/auth/register',register),web.post('/api/auth/login',login),web.get('/api/auth/me',me),web.get('/api/users/{id:[0-9]+}',get_user),web.patch('/api/users/me',patch_me),web.post('/api/workspaces',create_ws),web.get('/api/workspaces',list_ws),web.get('/api/workspaces/{slug}',detail_ws),web.get('/api/workspaces/{slug}/members',members),web.patch('/api/workspaces/{slug}',patch_workspace),web.patch('/api/workspaces/{slug}/members/{user_id:[0-9]+}',patch_member),web.post('/api/workspaces/{slug}/transfer_ownership',transfer),web.post('/api/workspaces/{slug}/invitations',create_inv),web.get('/api/workspaces/{slug}/invitations',list_inv),web.delete('/api/workspaces/{slug}/invitations/{code}',revoke_inv),web.post('/api/invitations/{code}/accept',accept_inv),web.post('/api/workspaces/{slug}/channels',create_channel),web.get('/api/workspaces/{slug}/groups',list_groups),web.post('/api/workspaces/{slug}/groups',create_group),web.patch('/api/workspaces/{slug}/groups/{handle}',patch_group),web.delete('/api/workspaces/{slug}/groups/{handle}',delete_group),web.post('/api/dms',create_dm),web.post('/api/files',upload_file),web.get('/api/files/{id:[0-9]+}',get_file),web.get('/api/files/{id:[0-9]+}/download',download_file),web.post('/api/channels/{id:[0-9]+}/join',join),web.get('/api/channels/{id:[0-9]+}/members',channel_members),web.post('/api/channels/{id:[0-9]+}/leave',leave_channel),web.patch('/api/channels/{id:[0-9]+}',patch_channel),web.post('/api/channels/{id:[0-9]+}/archive',archive_channel),web.post('/api/channels/{id:[0-9]+}/unarchive',unarchive_channel),web.get('/api/channels/{id:[0-9]+}/messages',messages),web.post('/api/channels/{id:[0-9]+}/messages',post_message),web.get('/api/messages/{id:[0-9]+}/replies',replies),web.patch('/api/messages/{id:[0-9]+}',edit_message),web.delete('/api/messages/{id:[0-9]+}',delete_message),web.post('/api/messages/{id:[0-9]+}/reactions',add_reaction),web.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}',remove_reaction),web.get('/api/search',search),web.post('/api/messages/{id:[0-9]+}/pin',pin_message),web.delete('/api/messages/{id:[0-9]+}/pin',unpin_message),web.get('/api/channels/{id:[0-9]+}/pins',list_pins),web.get('/api/channels/{id:[0-9]+}/read',get_read),web.post('/api/channels/{id:[0-9]+}/read',post_read),web.get('/api/ws',ws_handler)])
if __name__=='__main__': web.run_app(app,host='127.0.0.1',port=PORT,access_log=None)

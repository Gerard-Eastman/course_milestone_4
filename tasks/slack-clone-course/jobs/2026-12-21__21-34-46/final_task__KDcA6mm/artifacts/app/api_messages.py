import json
from aiohttp import web
from core import db,tx,now,parse_body,as_id,can_access,channel_obj,message_obj,emit,enc_cursor,dec_cursor,role_of,read_state,resolve_mentions,user_obj,is_ch_member,scrub_events
routes=web.RouteTableDef()
class Locked(web.HTTPException):
    status_code=423
    reason='Locked'
def err(status,msg):
    cls={400:web.HTTPBadRequest,403:web.HTTPForbidden,404:web.HTTPNotFound,409:web.HTTPConflict,423:Locked}.get(status,web.HTTPBadRequest)
    raise cls(text=json.dumps({'error':msg}),content_type='application/json')
def limit(request):
    x=request.query.get('limit','')
    if x=='': return 50
    if not x.isdigit() or not 1<=int(x)<=200: err(400,'invalid limit')
    return int(x)
def access(c,ch,uid,write=False):
    if not ch: err(404,'not found')
    if write and ch['is_archived']: err(423,'archived')
    if not can_access(c,ch['id'],uid): err(403,'forbidden')
def reactions(c,mid):
    rows=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()
    out=[]
    for r in rows:
        z=next((a for a in out if a['emoji']==r['emoji']),None)
        if z: z['user_ids'].append(r['user_id']); z['count']+=1
        else: out.append({'emoji':r['emoji'],'count':1,'user_ids':[r['user_id']]})
    return out
def command_of(body):
    if not isinstance(body,str) or not body.startswith('/') or body.startswith('//'): return None,None
    z=body[1:]
    if not z or z[0].isspace(): err(400,'unknown command')
    parts=z.split(None,1); command=parts[0]
    text=parts[1].strip() if len(parts)>1 else ''
    if command not in ('me','shrug','topic','invite','archive','unarchive'): err(400,'unknown command')
    return command,text

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(request):
    x=parse_body(await request.read()); c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not ch: err(404,'not found')
    body=x.get('body')
    command,text=command_of(body)
    if ch['is_archived'] and command!='unarchive': err(423,'archived')
    if command=='unarchive':
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if not w or w['owner_id']!=request['user']['id']: err(403,'forbidden')
        if ch['is_archived']:
            with tx(c):
                c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
                ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                emit(c,ch['id'],'channel.unarchived',{'channel':channel_obj(ch2)})
            c.close(); return web.json_response({'message':None,'channel':channel_obj(ch2)},status=201)
        c.close(); return web.json_response({'message':None,'channel':channel_obj(ch)},status=201)
    access(c,ch,request['user']['id'],True)
    if command=='me' and not text: err(400,'text required')
    if command=='shrug':
        body=text+' ¯\\_(ツ)_/¯' if text else '¯\\_(ツ)_/¯'
    elif command in ('topic','invite','archive'):
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        if command=='topic':
            if not is_ch_member(c,ch['id'],request['user']['id']) and (not w or w['owner_id']!=request['user']['id']): err(403,'forbidden')
            if len(text)>250: err(400,'invalid topic')
            with tx(c):
                c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
                ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                emit(c,ch['id'],'channel.updated',{'channel':channel_obj(ch2)})
            c.close(); return web.json_response({'message':None,'channel':channel_obj(ch2)},status=201)
        if command=='archive':
            if not w or w['owner_id']!=request['user']['id']: err(403,'forbidden')
            ch2=ch
            if not ch['is_archived']:
                with tx(c):
                    c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],))
                    ch2=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                    emit(c,ch['id'],'channel.archived',{'channel':channel_obj(ch2)})
            c.close(); return web.json_response({'message':None,'channel':channel_obj(ch2)},status=201)
        if not (text.startswith('@') and len(text)>1 and text[1:].isalnum() or text.startswith('@') and len(text)>1):
            err(400,'invalid invite')
        username=text[1:]
        u=c.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
        if not u or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone(): err(400,'invalid invite')
        if not is_ch_member(c,ch['id'],u['id']):
            with tx(c):
                c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],u['id'],now()))
                emit(c,ch['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        c.close(); return web.json_response({'message':None,'channel':channel_obj(ch),'invited_user':user_obj(u)},status=201)

    if not isinstance(body,str) or not body.strip(): err(400,'invalid body')
    file_ids=x.get('file_ids')
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list) or len(set(map(str,file_ids)))!=len(file_ids): err(400,'invalid files')
    ids=[]
    for fid in file_ids:
        z=as_id(fid)
        if z is None: err(400,'invalid files')
        ids.append(z)
    if ids:
        qs=','.join('?' for _ in ids)
        fs=c.execute('SELECT * FROM files WHERE id IN ('+qs+')',(ids)).fetchall()
        if len(fs)!=len(ids) or any(r['uploader_id']!=request['user']['id'] or r['message_id'] is not None for r in fs): err(400,'invalid files')
    parent=x.get('parent_id')
    if parent is not None:
        pid=as_id(parent)
        if pid is None: err(400,'invalid parent')
        pr=c.execute('SELECT * FROM messages WHERE id=?',(pid,)).fetchone()
        if not pr or pr['deleted']: err(404,'parent not found')
        if pr['channel_id']!=ch['id']: err(400,'parent channel mismatch')
        parent=pid
    with tx(c):
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(ch['id'],request['user']['id'],body,parent,now()))
        r=c.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone()
        w=c.execute('SELECT workspace_id FROM channels WHERE id=?',(ch['id'],)).fetchone()
        author_id=int(r['author_id'])
        for uid in resolve_mentions(c,body,author_id,ch['id'],w['workspace_id']):
            if int(uid) != author_id: c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],int(uid)))
        c.execute('DELETE FROM mentions WHERE message_id=? AND user_id=?',(r['id'],r['author_id']))
        for pos,fid in enumerate(ids): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(r['id'],pos,fid))
        r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); m=message_obj(c,r)
        m['mentions']=[int(uid) for uid in m['mentions'] if int(uid) not in (int(m['author_id']),int(request['user']['id']))]
        ev=emit(c,ch['id'],'message.reply' if parent else 'message.created',{'message':m,**({'parent_id':parent} if parent else {})})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(ev['event_id'],r['id']))
    m=message_obj(c,r)
    m['mentions']=[int(uid) for uid in m['mentions'] if int(uid) not in (int(m['author_id']),int(request['user']['id']))]
    c.close(); return web.json_response({'message':m},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(request):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone(); access(c,ch,request['user']['id'])
    n=limit(request); cur=dec_cursor(request.query.get('cursor'),'messages') if request.query.get('cursor') else None
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[ch['id']]
    if cur is not None:q+=' AND id<?';args.append(cur)
    rows=c.execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,r) for r in rows]; nxt=enc_cursor('messages',rows[-1]['id']) if more else None
    c.close(); return web.json_response({'messages':out,'next_cursor':nxt})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def list_replies(request):
    c=db(); parent=c.execute('SELECT * FROM messages WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not parent or parent['deleted']: err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(parent['channel_id'],)).fetchone(); access(c,ch,request['user']['id'])
    n=limit(request); cur=dec_cursor(request.query.get('cursor'),'replies') if request.query.get('cursor') else None
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[parent['id']]
    if cur is not None:q+=' AND id>?';args.append(cur)
    rows=c.execute(q+' ORDER BY id ASC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[message_obj(c,r) for r in rows]; nxt=enc_cursor('replies',rows[-1]['id']) if more else None
    c.close(); return web.json_response({'replies':out,'next_cursor':nxt})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(request):
    x=parse_body(await request.read()); c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r:err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone(); access(c,ch,request['user']['id'],True)
    if r['author_id']!=request['user']['id']:err(403,'forbidden')
    if r['deleted']:err(409,'deleted')
    body=x.get('body')
    if not isinstance(body,str) or not body.strip():err(400,'invalid body')
    with tx(c):
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,now(),r['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        for uid in resolve_mentions(c,body,r['author_id'],ch['id'],ch['workspace_id']):
            if int(uid) != int(r['author_id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],int(uid)))
        c.execute('DELETE FROM mentions WHERE message_id=? AND user_id=?',(r['id'],r['author_id']))
        r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); m=message_obj(c,r); emit(c,ch['id'],'message.updated',{'message':m})
    c.close(); return web.json_response({'message':m})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(request):
    c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r:err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone(); access(c,ch,request['user']['id'],True)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if r['author_id']!=request['user']['id'] and w['owner_id']!=request['user']['id']:err(403,'forbidden')
    if not r['deleted']:
        with tx(c):
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
            scrub_events(c,r)
            emit(c,ch['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    c.close(); return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(request):
    x=parse_body(await request.read()); emoji=x.get('emoji'); c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r:err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone(); access(c,ch,request['user']['id'],True)
    if r['deleted']:err(404,'not found')
    if not isinstance(emoji,str) or not emoji:err(400,'invalid emoji')
    existed=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji)).fetchone()
    if not existed:
        with tx(c):
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],request['user']['id'],emoji))
            emit(c,ch['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(c,r['id'])})
    out=reactions(c,r['id']); c.close(); return web.json_response({'reactions':out})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(request):
    c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r:err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone(); access(c,ch,request['user']['id'],True)
    if r['deleted']:err(404,'not found')
    emoji=request.match_info['emoji']; existed=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji)).fetchone()
    if existed:
        with tx(c):
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji))
            emit(c,ch['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(c,r['id'])})
    out=reactions(c,r['id']); c.close(); return web.json_response({'reactions':out})
@routes.get('/api/search')
async def search(request):
    q=request.query.get('q','').strip()
    if not q: err(400,'invalid query')
    c=db(); n=limit(request); cur=dec_cursor(request.query.get('cursor'),'search') if request.query.get('cursor') else None
    wid=request.query.get('workspace_id')
    if wid is not None and not wid.isdigit(): err(400,'invalid workspace')
    rows=c.execute("SELECT m.* FROM messages m WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\' ORDER BY m.id DESC",('%'+q.replace('%','\\%').replace('_','\\_')+'%',)).fetchall()
    out=[]
    for r in rows:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
        if can_access(c,ch['id'],request['user']['id']) and (wid is None or ch['workspace_id']==int(wid)) and (cur is None or r['id']<cur): out.append(r)
    more=len(out)>n; out=out[:n]; result=[message_obj(c,r) for r in out]
    nxt=enc_cursor('search',out[-1]['id']) if more else None; c.close()
    return web.json_response({'results':result,'next_cursor':nxt})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(request):
    c=db(); r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(request.match_info['id']),)).fetchone()
    if not r: err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone(); access(c,ch,request['user']['id'],True)
    z=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    if not z:
        with tx(c): c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],ch['id'],request['user']['id'],now()))
        z=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    o={'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}; c.close(); return web.json_response({'pin':o})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(request):
    c=db(); r=c.execute('SELECT * FROM messages WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r or r['deleted']: err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)); ch=ch.fetchone(); access(c,ch,request['user']['id'],True)
    with tx(c): c.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    c.close(); return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(request):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone(); access(c,ch,request['user']['id'])
    n=limit(request); cur=dec_cursor(request.query.get('cursor'),'pins') if request.query.get('cursor') else None
    q='SELECT * FROM pins WHERE channel_id=?'; args=[ch['id']]
    if cur is not None:q+=' AND id<?'; args.append(cur)
    rows=c.execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for z in rows:
        m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(z['message_id'],)).fetchone()
        if m: out.append({'message':message_obj(c,m),'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at'],'message_id':z['message_id']})
    nxt=enc_cursor('pins',rows[-1]['id']) if more and rows else None; c.close(); return web.json_response({'pins':out,'next_cursor':nxt})
@routes.get('/api/channels/{id:[0-9]+}/read')
async def get_read(request):
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone(); access(c,ch,request['user']['id']); o=read_state(c,request['user']['id'],ch['id']); c.close(); return web.json_response({'read_state':o})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def post_read(request):
    x=parse_body(await request.read()); n=x.get('last_read_event_id')
    if not isinstance(n,int) or isinstance(n,bool) or n<0: err(400,'invalid read state')
    c=db(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(request.match_info['id']),)).fetchone(); access(c,ch,request['user']['id'])
    old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(request['user']['id'],ch['id'])).fetchone()
    with tx(c):
        value=max(int(old[0]),n) if old else n
        if old: c.execute('UPDATE read_state SET last_read_event_id=? WHERE user_id=? AND channel_id=?',(value,request['user']['id'],ch['id']))
        else: c.execute('INSERT INTO read_state VALUES(?,?,?)',(request['user']['id'],ch['id'],value))
    o=read_state(c,request['user']['id'],ch['id']); c.close(); return web.json_response({'read_state':o})

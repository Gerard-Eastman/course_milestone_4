from aiohttp import web
import core, json, re
routes=web.RouteTableDef()
def err(msg,status=400): raise core.APIError(status,msg)
def limit(request):
    x=request.query.get('limit')
    if x is None or x=='': return 50
    if not x.isdigit() or not 1<=int(x)<=200: err('invalid limit')
    return int(x)
def message_row(mid):
    r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: err('message not found',404)
    return r
def reactions(mid):
    rows=core.db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()
    out=[]
    for r in rows:
        found=next((x for x in out if x['emoji']==r['emoji']),None)
        if found:
            found['user_ids'].append(int(r['user_id'])); found['count']+=1
        else: out.append({'emoji':r['emoji'],'count':1,'user_ids':[int(r['user_id'])]})
    return out
def msg_obj(r):
    x=core.message_obj(r)
    x['reactions']=reactions(r['id'])
    return x
def command_of(raw):
    if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'):
        return None,None
    rest=raw[1:]
    if not rest or rest.startswith(' ') or rest.startswith('\t'):
        return '', ''
    parts=rest.split(None,1)
    cmd=parts[0]
    text=parts[1].strip() if len(parts)>1 else ''
    return cmd,text

def add_channel_member(c,ch,target):
    existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],target)).fetchone()
    if existed: return False
    c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],target,core.now()))
    u=c.execute('SELECT * FROM users WHERE id=?',(target,)).fetchone()
    core.emit(c,ch['id'],'member.joined',{'user_id':target,'user':core.user_obj(u)})
    return True

def side_effect_command(c,ch,uid,cmd,text):
    w=core.get_ws(ch['workspace_id'])
    if cmd=='topic':
        if not core.is_ch_member(uid,ch['id']) and uid!=w['owner_id']: err('forbidden',403)
        if len(text)>250: err('invalid topic')
        c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
        fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit(c,ch['id'],'channel.updated',{'channel':core.channel_obj(fresh)})
        return {'message':None,'channel':core.channel_obj(fresh)}
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): err('invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not core.role_of(u['id'],ch['workspace_id']): err('invalid invite')
        add_channel_member(c,ch,int(u['id']))
        fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        return {'message':None,'channel':core.channel_obj(fresh),'invited_user':core.user_obj(u)}
    if cmd in ('archive','unarchive'):
        if uid!=w['owner_id']: err('forbidden',403)
        value=cmd=='archive'
        changed=bool(ch['is_archived']) != value
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(value),ch['id']))
        fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        if changed:
            core.emit(c,ch['id'],'channel.archived' if value else 'channel.unarchived',{'channel':core.channel_obj(fresh)})
        return {'message':None,'channel':core.channel_obj(fresh)}
    err('unknown command')

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(request):
    cid=int(request.match_info['id']); ch=core.get_channel(cid); uid=request['user']['id']
    b=await core.parse_body(request); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): err('invalid body')
    cmd,text=command_of(body)
    if ch['is_archived'] and cmd!='unarchive': err('channel is archived',423)
    core.need_access(uid,cid)
    is_command=body.startswith('/') and not body.startswith('//')
    if is_command:
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): err('unknown command')
        if cmd=='unarchive' and not uid==core.get_ws(ch['workspace_id'])['owner_id']: err('forbidden',403)
    parent=b.get('parent_id')
    if parent is not None:
        pid=core.as_id(parent)
        if pid is None: err('invalid parent_id')
        pr=core.db().execute('SELECT * FROM messages WHERE id=?',(pid,)).fetchone()
        if not pr or pr['deleted']: err('parent not found',404)
        if pr['channel_id']!=cid: err('parent channel mismatch')
        parent=pid
    else: parent=None
    fids=b.get('file_ids')
    if fids is None: fids=[]
    if cmd in ('topic','invite','archive','unarchive') and (parent is not None or fids): err('invalid command')
    if not isinstance(fids,list) or len(set(map(str,fids)))!=len(fids): err('invalid files')
    file_rows=[]
    for fid in fids:
        fid=core.as_id(fid)
        if fid is None: err('invalid files')
        fr=core.db().execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
        if not fr or fr['uploader_id']!=uid or fr['message_id'] is not None: err('invalid files')
        file_rows.append(fr)
    if cmd in ('topic','invite','archive','unarchive'):
        with core.tx() as c: result=side_effect_command(c,ch,uid,cmd,text)
        return web.json_response(result,status=201)
    if cmd=='me' and not text: err('invalid command')
    if cmd=='shrug':
        body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    with core.tx() as c:
        r=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,uid,body,parent,core.now()))
        mid=r.lastrowid
        kind='message.reply' if parent is not None else 'message.created'
        eid=core.emit(c,cid,kind,{'message':{'id':mid}})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
        for pos,fr in enumerate(file_rows): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=? AND message_id IS NULL',(mid,pos,fr['id']))
        core.resolve_mentions(c,body,uid,cid,mid)
        row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); obj=msg_obj(row)
        frame={'type':kind,'event_id':eid,'channel_id':cid,'message':obj}
        if parent is not None: frame['parent_id']=parent
        c.execute('UPDATE events SET payload=? WHERE channel_id=? AND event_id=?',(json.dumps(frame),cid,eid))
    return web.json_response({'message':obj},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(request):
    cid=int(request.match_info['id']); ch=core.get_channel(cid); core.need_access(request['user']['id'],cid)
    n=limit(request); last=core.dec_cursor(request.query.get('cursor'),'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[cid]
    if last is not None: q+=' AND id<?'; args.append(last)
    rows=core.db().execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[msg_obj(x) for x in rows],'next_cursor':core.enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def list_replies(request):
    mid=int(request.match_info['id']); parent=message_row(mid)
    if parent['deleted']: err('message not found',404)
    core.need_access(request['user']['id'],parent['channel_id'])
    n=limit(request); last=core.dec_cursor(request.query.get('cursor'),'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[mid]
    if last is not None: q+=' AND id>?'; args.append(last)
    rows=core.db().execute(q+' ORDER BY id ASC LIMIT ?',args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[msg_obj(x) for x in rows],'next_cursor':core.enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit_message(request):
    r=message_row(int(request.match_info['id'])); ch=core.get_channel(r['channel_id']); core.not_archived(ch)
    uid=request['user']['id']; core.need_access(uid,ch['id'])
    if r['author_id']!=uid: err('forbidden',403)
    if r['deleted']: err('message deleted',409)
    b=await core.parse_body(request); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): err('invalid body')
    with core.tx() as c:
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,core.now(),r['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        core.resolve_mentions(c,body,uid,ch['id'],r['id'])
        row=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); obj=msg_obj(row)
        core.emit(c,ch['id'],'message.updated',{'message':obj})
    return web.json_response({'message':obj})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete_message(request):
    r=message_row(int(request.match_info['id'])); ch=core.get_channel(r['channel_id']); core.not_archived(ch)
    uid=request['user']['id']; core.need_access(uid,ch['id'])
    w=core.get_ws(ch['workspace_id'])
    if r['author_id']!=uid and w['owner_id']!=uid: err('forbidden',403)
    if not r['deleted']:
        with core.tx() as c:
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
            core.emit(c,ch['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(request):
    r=message_row(int(request.match_info['id']))
    if r['deleted']: err('message not found',404)
    ch=core.get_channel(r['channel_id']); core.not_archived(ch)
    core.need_access(request['user']['id'],ch['id']); b=await core.parse_body(request); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: err('invalid emoji')
    uid=request['user']['id']
    with core.tx() as c:
        existed=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],uid,emoji)).fetchone()
        if not existed:
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],uid,emoji))
            core.emit(c,ch['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':uid,'reactions':reactions(r['id'])})
    return web.json_response({'reactions':reactions(r['id'])})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(request):
    r=message_row(int(request.match_info['id']))
    if r['deleted']: err('message not found',404)
    ch=core.get_channel(r['channel_id']); core.not_archived(ch)
    core.need_access(request['user']['id'],ch['id']); uid=request['user']['id']; emoji=request.match_info['emoji']
    with core.tx() as c:
        found=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],uid,emoji)).fetchone()
        if found:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],uid,emoji))
            core.emit(c,ch['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':uid,'reactions':reactions(r['id'])})
    return web.json_response({'reactions':reactions(r['id'])})

@routes.get('/api/search')
async def search(request):
    q=request.query.get('q')
    if not isinstance(q,str) or not q.strip(): err('invalid query')
    wid=request.query.get('workspace_id')
    if wid is not None:
        if not wid.isdigit(): err('invalid workspace_id')
        w=core.db().execute('SELECT * FROM workspaces WHERE id=?',(int(wid),)).fetchone()
        if not w or not core.role_of(request['user']['id'],w['id']): return web.json_response({'results':[],'next_cursor':None})
    n=limit(request); last=core.dec_cursor(request.query.get('cursor'),'search')
    pattern='%'+q.strip().lower().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
    sql="SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE ? ESCAPE '\\' AND (c.is_dm=0)"
    args=[pattern]
    if wid is not None: sql+=' AND c.workspace_id=?'; args.append(int(wid))
    sql+=' ORDER BY m.id DESC'
    rows=[]
    for r in core.db().execute(sql,args).fetchall():
        if core.can_access(request['user']['id'],r['channel_id']): rows.append(r)
    if last is not None: rows=[r for r in rows if r['id']<last]
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[msg_obj(r) for r in rows],'next_cursor':core.enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(request):
    r=message_row(int(request.match_info['id']))
    if r['deleted']: err('message not found',404)
    ch=core.get_channel(r['channel_id']); core.not_archived(ch); core.need_access(request['user']['id'],ch['id'])
    with core.tx() as c:
        x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
        if not x:
            c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],ch['id'],request['user']['id'],core.now()))
            x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    return web.json_response({'pin':{'message_id':int(x['message_id']),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(request):
    r=message_row(int(request.match_info['id']))
    if r['deleted']: err('message not found',404)
    ch=core.get_channel(r['channel_id']); core.not_archived(ch); core.need_access(request['user']['id'],ch['id'])
    with core.tx() as c: c.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(request):
    cid=int(request.match_info['id']); core.need_access(request['user']['id'],cid)
    n=limit(request); last=core.dec_cursor(request.query.get('cursor'),'pins')
    sql='SELECT p.id AS pin_row_id,p.message_id AS pin_message_id,p.pinned_by,p.pinned_at,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'; args=[cid]
    if last is not None: sql+=' AND p.id<?'; args.append(last)
    rows=core.db().execute(sql+' ORDER BY p.id DESC LIMIT ?',args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    out=[{'message':msg_obj(x),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at'],'message_id':int(x['pin_message_id'])} for x in rows]
    return web.json_response({'pins':out,'next_cursor':core.enc_cursor('pins',rows[-1]['pin_row_id']) if more else None})

from aiohttp import web
from core import *
routes=web.RouteTableDef()
def lim(req):
    x=req.query.get('limit')
    if x in (None,''): return 50
    if not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def message_channel(c,mid):
    r=c.execute('SELECT m.*,c.is_archived,c.workspace_id FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.id=?',(mid,)).fetchone()
    if not r: fail(404,'message not found')
    return r
def check_write(c,ch,uid):
    not_archived(ch); need_access(c,uid,ch)
def reactions(c,mid):
    out=[]
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall():
        z=next((q for q in out if q['emoji']==x['emoji']),None)
        if not z: z={'emoji':x['emoji'],'count':0,'user_ids':[]}; out.append(z)
        z['count']+=1; z['user_ids'].append(int(x['user_id']))
    return out
def command_of(raw):
    if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
    z=raw[1:]
    if z and z[0].isspace(): fail(400,'unknown command')
    parts=z.split(None,1); cmd=parts[0] if parts else ''
    text=parts[1].strip() if len(parts)>1 else ''
    if cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
    return cmd,text
def side_effect_command(c,ch,uid,cmd,text):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not is_ch_member(c,ch['id'],uid) and (not w or w['owner_id']!=uid): fail(403,'forbidden')
        if len(text)>250: fail(400,'invalid topic')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(get_channel(c,ch['id']))})
        return {'message':None,'channel':channel_obj(get_channel(c,ch['id']))}
    if cmd in ('archive','unarchive'):
        if not w or w['owner_id']!=uid: fail(403,'forbidden')
        want=cmd=='archive'
        if bool(ch['is_archived'])!=want:
            with tx(c):
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(want),ch['id']))
                emit(c,ch['id'],'channel.archived' if want else 'channel.unarchived',{'channel':channel_obj(get_channel(c,ch['id']))})
        return {'message':None,'channel':channel_obj(get_channel(c,ch['id']))}
    if cmd=='invite':
        if not text.startswith('@') or len(text)<2 or not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not role_of(c,ch['workspace_id'],u['id']): fail(400,'invalid invite')
        if not is_ch_member(c,ch['id'],u['id']):
            with tx(c):
                c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],u['id'],now()))
                emit(c,ch['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return {'message':None,'invited_user':user_obj(u),'channel':channel_obj(get_channel(c,ch['id']))}
    return None
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); b=await parse_body(req); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
    cmd,text=command_of(body)
    if not (cmd=='unarchive'):
        not_archived(ch)
    need_access(c,req['user']['id'],ch)
    if cmd in ('topic','invite','archive','unarchive'):
        return web.json_response(side_effect_command(c,ch,req['user']['id'],cmd,text),status=201)
    if cmd=='me' and not text: fail(400,'empty command')
    if cmd=='shrug': body=text+' ¯\\_(ツ)_/¯' if text else '¯\\_(ツ)_/¯'
    file_ids=b.get('file_ids')
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list): fail(400,'invalid file_ids')
    checked=[]
    for fid in file_ids:
        x=as_id(fid)
        if x is None or x in checked: fail(400,'invalid file_id')
        f=c.execute('SELECT * FROM files WHERE id=?',(x,)).fetchone()
        if not f or f['uploader_id']!=req['user']['id'] or c.execute('SELECT 1 FROM file_attachments WHERE file_id=?',(x,)).fetchone(): fail(400,'invalid file attachment')
        checked.append(x)
    parent=b.get('parent_id')
    if parent is not None:
        pid=as_id(parent)
        if pid is None: fail(400,'invalid parent_id')
        pr=c.execute('SELECT * FROM messages WHERE id=?',(pid,)).fetchone()
        if not pr or pr['deleted']: fail(404,'parent not found')
        if pr['channel_id']!=ch['id']: fail(400,'parent channel mismatch')
        parent=pid
    with tx(c):
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(ch['id'],req['user']['id'],body,parent,now()))
        mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        for pos,fid in enumerate(checked):
            c.execute('INSERT INTO file_attachments(file_id,message_id) VALUES(?,?)',(fid,mid))
            c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,fid))
        for muid in resolve_mentions(c,body,ch,req['user']['id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,muid))
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        mo=message_obj(c,r); kind='message.reply' if parent is not None else 'message.created'
        ev=emit(c,ch['id'],kind,{'message':mo,**({'parent_id':parent} if parent is not None else {})})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(ev['event_id'],mid))
        mo=message_obj(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())
    return web.json_response({'message':mo},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); need_access(c,req['user']['id'],ch); n=lim(req); cur=dec_cursor(req.query.get('cursor'),'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[ch['id']]
    if cur: q+=' AND id<?'; args.append(cur)
    q+=' ORDER BY id DESC LIMIT ?'; args.append(n+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[message_obj(c,x) for x in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    c=req.app['db']; parent=message_channel(c,int(req.match_info['id']))
    if parent['deleted']: fail(404,'message not found')
    ch=get_channel(c,parent['channel_id']); need_access(c,req['user']['id'],ch); n=lim(req); cur=dec_cursor(req.query.get('cursor'),'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[parent['id']]
    if cur: q+=' AND id>?'; args.append(cur)
    q+=' ORDER BY id ASC LIMIT ?'; args.append(n+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[message_obj(c,x) for x in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    c=req.app['db']; r=message_channel(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    if r['deleted']: fail(409,'message deleted')
    need_access(c,req['user']['id'],ch)
    if r['author_id']!=req['user']['id']: fail(403,'forbidden')
    b=await parse_body(req); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
    with tx(c):
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,now(),r['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        for muid in resolve_mentions(c,body,ch,r['author_id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],muid))
        mo=message_obj(c,c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()); emit(c,ch['id'],'message.updated',{'message':mo})
    return web.json_response({'message':mo})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    c=req.app['db']; r=message_channel(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    owner=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['owner_id']
    if req['user']['id'] not in (r['author_id'],owner): fail(403,'forbidden')
    if not r['deleted']:
        with tx(c):
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
            emit(c,ch['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    c=req.app['db']; r=message_channel(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    if r['deleted']: fail(404,'message not found')
    need_access(c,req['user']['id'],ch); b=await parse_body(req); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
    old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],emoji)).fetchone()
    if not old:
        with tx(c):
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],req['user']['id'],emoji))
            emit(c,ch['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':reactions(c,r['id'])})
    return web.json_response({'reactions':reactions(c,r['id'])})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    c=req.app['db']; r=message_channel(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    if r['deleted']: fail(404,'message not found')
    need_access(c,req['user']['id'],ch); emoji=req.match_info['emoji']
    old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],emoji)).fetchone()
    if old:
        with tx(c):
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],emoji))
            emit(c,ch['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':reactions(c,r['id'])})
    return web.json_response({'reactions':reactions(c,r['id'])})
@routes.get('/api/search')
async def search(req):
    c=req.app['db']; q=req.query.get('q','').strip()
    if not q: fail(400,'query required')
    n=lim(req); cur=dec_cursor(req.query.get('cursor'),'search'); wid=req.query.get('workspace_id')
    if wid is not None:
        wi=as_id(wid)
        if wi is None: fail(400,'invalid workspace_id')
        if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wi,req['user']['id'])).fetchone(): return web.json_response({'results':[],'next_cursor':None})
    pat='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
    sql="SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND m.body LIKE ? ESCAPE ? AND ch.is_dm=0 AND (EXISTS(SELECT 1 FROM channel_members cm WHERE cm.channel_id=ch.id AND cm.user_id=?) OR (ch.is_private=0 AND EXISTS(SELECT 1 FROM members mm WHERE mm.workspace_id=ch.workspace_id AND mm.user_id=? AND mm.role IN ('owner','admin','member'))))"
    args=[pat,'\\',req['user']['id'],req['user']['id']]
    if wid is not None: sql+=' AND ch.workspace_id=?'; args.append(as_id(wid))
    if cur: sql+=' AND m.id<?'; args.append(cur)
    sql+=' ORDER BY m.id DESC LIMIT ?'; args.append(n+1)
    rows=c.execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[message_obj(c,x) for x in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    c=req.app['db']; r=message_channel(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    if r['deleted']: fail(404,'message not found')
    need_access(c,req['user']['id'],ch); old=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    if old: x=old
    else:
        with tx(c):
            c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],ch['id'],req['user']['id'],now()))
        x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    return web.json_response({'pin':{'message_id':int(x['message_id']),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    c=req.app['db']; r=message_channel(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    if r['deleted']: fail(404,'message not found')
    need_access(c,req['user']['id'],ch)
    with tx(c): c.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(req):
    c=req.app['db']; ch=get_channel(c,int(req.match_info['id'])); need_access(c,req['user']['id'],ch); n=lim(req); cur=dec_cursor(req.query.get('cursor'),'pins')
    sql='SELECT p.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'; args=[ch['id']]
    if cur: sql+=' AND p.id<?'; args.append(cur)
    sql+=' ORDER BY p.id DESC LIMIT ?'; args.append(n+1)
    rows=c.execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[{'message':message_obj(c,c.execute('SELECT * FROM messages WHERE id=?',(r['message_id'],)).fetchone()),'pinned_by':int(r['pinned_by']),'pinned_at':r['pinned_at'],'message_id':int(r['message_id'])} for r in rows]
    return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['id']) if more else None})

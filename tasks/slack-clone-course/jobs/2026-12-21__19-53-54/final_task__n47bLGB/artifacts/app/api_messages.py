from aiohttp import web
from core import *
from api_channels import get_channel
routes=web.RouteTableDef()
def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        z=raw[1:]
        if not z or z[0].isspace(): fail(400,'unknown command')
        parts=z.split(None,1); cmd=parts[0] if parts else ''
        text=parts[1].strip() if len(parts)>1 else ''
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
        return cmd,text
    except Exception:
        raise

async def side_effect_command(request,c,cmd,text):
    uid=request['user']['id']; w=db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not (is_ch_member(uid,c['id']) or w['owner_id']==uid):fail(403,'forbidden')
        if len(text)>250:fail(400,'invalid topic')
        with tx() as x:
            x.execute('UPDATE channels SET topic=? WHERE id=?',(text,c['id']))
            emit(x,c['id'],'channel.updated',{'channel':channel_obj(x.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
        return {'message':None,'channel':channel_obj(get_channel(c['id']))}
    if cmd=='invite':
        if not text.startswith('@') or len(text)<2:fail(400,'invalid invite')
        u=db().execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not role_of(u['id'],c['workspace_id']):fail(400,'invalid invite')
        if not is_ch_member(u['id'],c['id']):
            with tx() as x:
                x.execute('INSERT INTO channel_members VALUES(?,?,?)',(c['id'],u['id'],now()))
                emit(x,c['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return {'message':None,'channel':channel_obj(get_channel(c['id'])),'invited_user':user_obj(u)}
    if cmd in ('archive','unarchive'):
        if uid!=w['owner_id']:fail(403,'forbidden')
        val=1 if cmd=='archive' else 0
        if bool(c['is_archived'])!=bool(val):
            with tx() as x:
                x.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,c['id']))
                emit(x,c['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(x.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone())})
        return {'message':None,'channel':channel_obj(get_channel(c['id']))}
def lim(request):
    x=request.query.get('limit','50')
    if x=='':x='50'
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200:fail(400,'invalid limit')
    return int(x)
def msg(mid):
    r=db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r:fail(404,'message not found')
    return r
def live(mid):
    r=msg(mid)
    if r['deleted']:fail(404,'message not found')
    return r
def cursor(request,name):
    return dec_cursor(request.query.get('cursor'),name)
def page(rows,n,name,forward=False):
    more=len(rows)>n; rows=rows[:n]
    nxt=enc_cursor(name,rows[-1]['id']) if more and rows else None
    return rows,nxt
@routes.post('/api/channels/{id}/messages')
async def post(request):
    c=get_channel(as_id(request.match_info['id']))
    b=await parse_body(request); body=b.get('body')
    cmd,text=(command_of(body) if isinstance(body,str) else (None,None))
    if cmd=='unarchive':
        if request['user']['id']!=db().execute('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()['owner_id']:fail(403,'forbidden')
    else:not_archived(c)
    need_access(request['user']['id'],c['id'])
    if not isinstance(body,str) or not body.strip():fail(400,'invalid body')
    if cmd in ('topic','invite','archive','unarchive'):
        return web.json_response(await side_effect_command(request,c,cmd,text),status=201)
    if cmd=='me' and not text:fail(400,'text required')
    if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    elif cmd=='me': body=body
    file_ids=b.get('file_ids')
    if file_ids is None:file_ids=[]
    if not isinstance(file_ids,list) or len(set(map(str,file_ids)))!=len(file_ids):fail(400,'invalid files')
    frows=[]
    for fid in file_ids:
        fid=as_id(fid)
        if fid is None:fail(400,'invalid files')
        fr=db().execute('SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,request['user']['id'])).fetchone()
        if not fr:fail(400,'invalid files')
        frows.append(fr)
    parent=b.get('parent_id')
    if parent is not None:
        parent=as_id(parent)
        if parent is None:fail(400,'invalid parent')
        p=live(parent)
        if p['channel_id']!=c['id']:fail(400,'parent channel mismatch')
    t=now(); uid=request['user']['id']
    with tx() as x:
        cur=x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(c['id'],uid,body,parent,t))
        mid=cur.lastrowid
        r=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        w=db().execute('SELECT workspace_id FROM channels WHERE id=?',(c['id'],)).fetchone()
        for i,fr in enumerate(frows): x.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,i,fr['id']))
        for mention in resolve_mentions(body,uid,w['workspace_id'],c['id']): x.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,mention))
        r=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        eid,payload=emit(x,c['id'],'message.reply' if parent is not None else 'message.created',{'message':message_obj(r),**({'parent_id':parent} if parent is not None else {})})
        x.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
    return web.json_response({'message':message_obj(msg(mid))},status=201)
@routes.get('/api/channels/{id}/messages')
async def history(request):
    c=get_channel(as_id(request.match_info['id'])); need_access(request['user']['id'],c['id']); n=lim(request); last=cursor(request,'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'; a=[c['id']]
    if last is not None:q+=' AND id<?';a.append(last)
    rows=db().execute(q+' ORDER BY id DESC LIMIT ?',a+[n+1]).fetchall(); rows,nxt=page(rows,n,'messages')
    return web.json_response({'messages':[message_obj(x) for x in rows],'next_cursor':nxt})
@routes.get('/api/messages/{id}/replies')
async def replies(request):
    p=live(as_id(request.match_info['id'])); need_access(request['user']['id'],p['channel_id']); n=lim(request); last=cursor(request,'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';a=[p['id']]
    if last is not None:q+=' AND id>?';a.append(last)
    rows=db().execute(q+' ORDER BY id ASC LIMIT ?',a+[n+1]).fetchall(); rows,nxt=page(rows,n,'replies')
    return web.json_response({'replies':[message_obj(x) for x in rows],'next_cursor':nxt})
@routes.patch('/api/messages/{id}')
async def edit(request):
    r=msg(as_id(request.match_info['id'])); c=get_channel(r['channel_id']); not_archived(c)
    if r['deleted']:fail(409,'deleted message')
    if r['author_id']!=request['user']['id']:fail(403,'forbidden')
    b=await parse_body(request); body=b.get('body')
    if not isinstance(body,str) or not body.strip():fail(400,'invalid body')
    with tx() as x:
        t=now();x.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,t,r['id']))
        x.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        w=db().execute('SELECT workspace_id FROM channels WHERE id=?',(c['id'],)).fetchone()
        for mention in resolve_mentions(body,r['author_id'],w['workspace_id'],c['id']): x.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],mention))
        edited=message_obj(x.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())
        emit(x,c['id'],'message.updated',{'message':edited})
    return web.json_response({'message':edited})
@routes.delete('/api/messages/{id}')
async def delete(request):
    r=msg(as_id(request.match_info['id'])); c=get_channel(r['channel_id']); not_archived(c)
    w=db().execute('SELECT * FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone()
    if r['deleted']:return web.json_response({'deleted':True})
    if r['author_id']!=request['user']['id'] and w['owner_id']!=request['user']['id']:fail(403,'forbidden')
    with tx() as x:
        x.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
        emit(x,c['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})
def reactions(mid):
    out=[]
    for e in db().execute('SELECT emoji,MIN(rowid) first FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY first',(mid,)):
        ids=[x['user_id'] for x in db().execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(mid,e['emoji']))]
        out.append({'emoji':e['emoji'],'count':len(ids),'user_ids':ids})
    return out
@routes.post('/api/messages/{id}/reactions')
async def add_reaction(request):
    r=live(as_id(request.match_info['id'])); c=get_channel(r['channel_id']);not_archived(c);need_access(request['user']['id'],c['id'])
    b=await parse_body(request); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji:fail(400,'invalid emoji')
    uid=request['user']['id']; exists=db().execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],uid,emoji)).fetchone()
    if not exists:
        with tx() as x:
            x.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],uid,emoji))
            emit(x,c['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':uid,'reactions':reactions(r['id'])})
    return web.json_response({'reactions':reactions(r['id'])})
@routes.delete('/api/messages/{id}/reactions/{emoji}')
async def remove_reaction(request):
    r=live(as_id(request.match_info['id']));c=get_channel(r['channel_id']);not_archived(c);need_access(request['user']['id'],c['id'])
    emoji=request.match_info['emoji'];uid=request['user']['id']
    if db().execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],uid,emoji)).fetchone():
        with tx() as x:
            x.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],uid,emoji))
            emit(x,c['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':uid,'reactions':reactions(r['id'])})
    return web.json_response({'reactions':reactions(r['id'])})
@routes.get('/api/search')
async def search(request):
    q=request.query.get('q','').strip()
    if not q:fail(400,'query required')
    n=lim(request);last=cursor(request,'search');wid=request.query.get('workspace_id')
    if wid is not None and as_id(wid) is None:fail(400,'invalid workspace')
    pat='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
    rows=db().execute('SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND m.body LIKE ? ESCAPE "\\" AND (? IS NULL OR c.workspace_id=?) ORDER BY m.id DESC',(pat,wid,as_id(wid))).fetchall()
    rows=[r for r in rows if (last is None or r['id']<last) and can_access(request['user']['id'],r['channel_id'])]
    rows,nxt=page(rows,n,'search')
    return web.json_response({'results':[message_obj(x) for x in rows],'next_cursor':nxt})
@routes.post('/api/messages/{id}/pin')
async def pin(request):
    r=live(as_id(request.match_info['id']));c=get_channel(r['channel_id']);not_archived(c);need_access(request['user']['id'],c['id'])
    p=db().execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    if not p:
        t=now()
        with tx() as x:x.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],c['id'],request['user']['id'],t))
        p=db().execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    return web.json_response({'pin':{'message_id':p['message_id'],'pinned_by':p['pinned_by'],'pinned_at':p['pinned_at']}})
@routes.delete('/api/messages/{id}/pin')
async def unpin(request):
    r=live(as_id(request.match_info['id']));c=get_channel(r['channel_id']);not_archived(c);need_access(request['user']['id'],c['id'])
    with tx() as x:x.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id}/pins')
async def pins_list(request):
    c=get_channel(as_id(request.match_info['id']));need_access(request['user']['id'],c['id']);n=lim(request);last=cursor(request,'pins')
    q='SELECT p.id AS pin_id,p.message_id,p.pinned_by,p.pinned_at,m.id,m.channel_id,m.author_id,m.body,m.parent_id,m.event_id,m.created_at,m.edited_at,m.deleted FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0';a=[c['id']]
    if last is not None:q+=' AND p.id<?';a.append(last)
    rows=db().execute(q+' ORDER BY p.id DESC LIMIT ?',a+[n+1]).fetchall();more=len(rows)>n;rows=rows[:n]
    out=[{'message':message_obj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at'],'message_id':x['message_id']} for x in rows]
    return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['pin_id']) if more and rows else None})

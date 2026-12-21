import json
from aiohttp import web
import core
routes=web.RouteTableDef()

def limcur(request,kind):
    raw=request.query.get('limit','50')
    if raw=='': raw='50'
    if not isinstance(raw,str) or not raw.isdigit() or not 1<=int(raw)<=200: core.fail(400,'invalid limit')
    cur=request.query.get('cursor')
    last=None
    if cur:
        last=core.dec_cursor(cur,kind)
        if not core.is_int(last) or last<=0: core.fail(400,'invalid cursor')
    return int(raw),last

def message_obj(r):
    cid=r['channel_id']; mid=r['id']
    u=core.user_by_id(r['author_id'])
    attached=core.db().execute('SELECT f.* FROM files f JOIN message_files mf ON mf.file_id=f.id WHERE mf.message_id=? ORDER BY f.id',(mid,)).fetchall()
    file_objs=[{'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']} for x in attached]
    rc=core.db().execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(mid,)).fetchone()['n']
    reactions=[]
    for x in core.db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall():
        found=next((z for z in reactions if z['emoji']==x['emoji']),None)
        if not found:
            found={'emoji':x['emoji'],'count':0,'user_ids':[]}; reactions.append(found)
        found['user_ids'].append(x['user_id']); found['count']+=1
    return {'id':mid,'channel_id':cid,'author_id':r['author_id'],'author':core.user_obj(u),
            'body':r['body'],'parent_id':r['parent_id'],'reply_count':rc,
            'created_at':r['created_at'],'edited_at':r['edited_at'],'files':file_objs,
            'reactions':reactions,'mentions':[x['user_id'] for x in core.db().execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()]}

def event_message(r):
    return message_obj(r)

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(request):
    cid=int(request.match_info['id']); ch=core.not_archived(core.get_channel(cid))
    uid=request['user']['id']; core.need_access(uid,cid)
    b=core.parse_body(await request.read()); body=b.get('body')
    if isinstance(body,str) and body.startswith('/') and not body.startswith('//'):
        if body.startswith('/shrug'):
            rest=body[6:].strip(); body=(rest+' ' if rest else '')+'¯\\_(ツ)_/¯'
        elif body.startswith('/me '):
            body=body
        elif body=='/me': core.fail(400,'missing command text')
        elif body.startswith('/topic '):
            body=None
        elif body.startswith('/'):
            core.fail(400,'unknown command')
    if body is None:
        topic=b.get('body','')[7:].strip()
        if not topic: core.fail(400,'invalid topic')
        with core.tx() as c: c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,cid))
        return web.json_response({'message':None,'channel':core.channel_obj(core.get_channel(cid))},status=201)
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    parent=b.get('parent_id')
    if parent is not None:
        parent=core.as_id(parent)
        if parent is None or parent<=0: core.fail(400,'invalid parent_id')
        p=core.db().execute('SELECT * FROM messages WHERE id=?',(parent,)).fetchone()
        if not p or p['deleted']: core.fail(404,'parent not found')
        if p['channel_id']!=cid: core.fail(400,'parent channel mismatch')
    file_ids=b.get('file_ids')
    if file_ids is not None and not isinstance(file_ids,list): core.fail(400,'invalid file_ids')
    if file_ids:
        if any(core.as_id(x) is None for x in file_ids): core.fail(400,'invalid file')
        for fid in file_ids:
            fid=core.as_id(fid)
            fr=core.db().execute('SELECT uploader_id FROM files WHERE id=?',(fid,)).fetchone()
            already=core.db().execute('SELECT 1 FROM message_files WHERE file_id=?',(fid,)).fetchone()
            if not fr or fr['uploader_id']!=uid or already: core.fail(400,'invalid file')
    t=core.now()
    with core.tx() as c:
        mid=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,uid,body,parent,t)).lastrowid
        for fid in (file_ids or []): c.execute('INSERT INTO message_files(message_id,file_id) VALUES(?,?)',(mid,core.as_id(fid)))
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        ids=core.resolve_mentions(body,cid,uid)
        for x in ids: c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,x))
        kind='message.reply' if parent is not None else 'message.created'
        eid,payload=core.emit(c,cid,kind,{'message':event_message(r),**({'parent_id':parent} if parent is not None else {})})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); mo=event_message(r)
    mo=event_message(core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())
    return web.json_response({'message':mo},status=201)

@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(request):
    cid=int(request.match_info['id']); core.get_channel(cid); core.need_access(request['user']['id'],cid)
    n,last=limcur(request,'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[cid]
    if last is not None: q+=' AND id<?'; args.append(last)
    q+=' ORDER BY id DESC LIMIT ?'; args.append(n+1)
    rows=core.db().execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[message_obj(r) for r in rows],'next_cursor':core.enc_cursor('messages',rows[-1]['id']) if more else None})

@routes.get('/api/messages/{id:[0-9]+}/replies')
async def list_replies(request):
    pid=int(request.match_info['id']); p=core.db().execute('SELECT * FROM messages WHERE id=?',(pid,)).fetchone()
    if not p or p['deleted']: core.fail(404,'message not found')
    core.need_access(request['user']['id'],p['channel_id'])
    n,last=limcur(request,'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[pid]
    if last is not None: q+=' AND id>?'; args.append(last)
    q+=' ORDER BY id ASC LIMIT ?'; args.append(n+1)
    rows=core.db().execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[message_obj(r) for r in rows],'next_cursor':core.enc_cursor('replies',rows[-1]['id']) if more else None})

@routes.patch('/api/messages/{id:[0-9]+}')
async def edit_message(request):
    mid=int(request.match_info['id']); r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: core.fail(404,'message not found')
    core.not_archived(core.get_channel(r['channel_id']))
    if r['deleted']: core.fail(409,'message deleted')
    if r['author_id']!=request['user']['id']: core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    file_ids=b.get('file_ids')
    if file_ids is not None and not isinstance(file_ids,list): core.fail(400,'invalid file_ids')
    if file_ids:
        if any(core.as_id(x) is None for x in file_ids): core.fail(400,'invalid file')
        for fid in file_ids:
            fr=core.db().execute('SELECT uploader_id FROM files WHERE id=?',(core.as_id(fid),)).fetchone()
            if not fr or fr['uploader_id']!=uid: core.fail(400,'invalid file')
    t=core.now()
    with core.tx() as c:
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,t,mid))
        c.execute('DELETE FROM mentions WHERE message_id=?',(mid,))
        for x in core.resolve_mentions(body,r['channel_id'],r['author_id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,x))
        nr=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        mo=event_message(nr); core.emit(c,r['channel_id'],'message.updated',{'message':mo})
    return web.json_response({'message':mo})

@routes.delete('/api/messages/{id:[0-9]+}')
async def delete_message(request):
    mid=int(request.match_info['id']); r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: core.fail(404,'message not found')
    core.not_archived(core.get_channel(r['channel_id']))
    uid=request['user']['id']; w=core.db().execute('SELECT workspace_id FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if not r['deleted'] and r['author_id']!=uid and core.role_of(uid,w['workspace_id'])!='owner': core.fail(403,'forbidden')
    if not r['deleted']:
        with core.tx() as c:
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
            core.emit(c,r['channel_id'],'message.deleted',{'message_id':mid,'parent_id':r['parent_id'],'message':{'id':mid,'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})

@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(request):
    mid=int(request.match_info['id']); r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: core.fail(404,'message not found')
    core.not_archived(core.get_channel(r['channel_id'])); core.need_access(request['user']['id'],r['channel_id'])
    b=core.parse_body(await request.read()); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: core.fail(400,'invalid emoji')
    uid=request['user']['id']; exists=core.db().execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,uid,emoji)).fetchone()
    with core.tx() as c:
        if not exists:
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,uid,emoji))
            rr=message_obj(r)['reactions']; core.emit(c,r['channel_id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':uid,'reactions':rr})
    return web.json_response({'reactions':message_obj(r)['reactions']})

@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(request):
    mid=int(request.match_info['id']); r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: core.fail(404,'message not found')
    core.not_archived(core.get_channel(r['channel_id'])); core.need_access(request['user']['id'],r['channel_id'])
    uid=request['user']['id']; emoji=request.match_info['emoji']
    exists=core.db().execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,uid,emoji)).fetchone()
    with core.tx() as c:
        if exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,uid,emoji))
            core.emit(c,r['channel_id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':uid,'reactions':message_obj(r)['reactions']})
    return web.json_response({'reactions':message_obj(r)['reactions']})

@routes.get('/api/search')
async def search(request):
    q=request.query.get('q','').strip()
    if not q: core.fail(400,'invalid query')
    uid=request['user']['id']; n,last=limcur(request,'search')
    wid=request.query.get('workspace_id')
    if wid is not None:
        if not wid.isdigit(): core.fail(400,'invalid workspace_id')
        if not core.role_of(uid,int(wid)): return web.json_response({'results':[],'next_cursor':None})
    pattern='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
    rows=core.db().execute('SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND m.body LIKE ? ESCAPE "\\" ORDER BY m.id DESC',(pattern,)).fetchall()
    rows=[r for r in rows if core.can_access(uid,r['channel_id']) and (wid is None or r['channel_id'] and core.get_channel(r['channel_id'])['workspace_id']==int(wid))]
    if last is not None: rows=[r for r in rows if r['id']<last]
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[message_obj(r) for r in rows],'next_cursor':core.enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(request):
    mid=int(request.match_info['id']); r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: core.fail(404,'message not found')
    core.not_archived(core.get_channel(r['channel_id']))
    core.need_access(request['user']['id'],r['channel_id']); x=core.db().execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    if not x:
        with core.tx() as c:
            c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(mid,r['channel_id'],request['user']['id'],core.now()))
            x=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    return web.json_response({'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(request):
    mid=int(request.match_info['id']); r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: core.fail(404,'message not found')
    core.not_archived(core.get_channel(r['channel_id']))
    core.need_access(request['user']['id'],r['channel_id'])
    with core.tx() as c: c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def pins(request):
    cid=int(request.match_info['id']); core.get_channel(cid); core.need_access(request['user']['id'],cid); n,last=limcur(request,'pins')
    q='SELECT * FROM pins WHERE channel_id=?'; a=[cid]
    if last is not None: q+=' AND id<?'; a.append(last)
    q+=' ORDER BY id DESC LIMIT ?'; a.append(n+1); rows=core.db().execute(q,a).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for x in rows:
        r=core.db().execute('SELECT * FROM messages WHERE id=? AND deleted=0',(x['message_id'],)).fetchone()
        if r: out.append({'message':message_obj(r),'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
    return web.json_response({'pins':out,'next_cursor':core.enc_cursor('pins',rows[-1]['id']) if more and rows else None})

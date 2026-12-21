from aiohttp import web
import core, json, re
routes=web.RouteTableDef()
def limit(req):
    x=req.query.get('limit','50')
    if x=='': x='50'
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: core.fail(400,'invalid limit')
    return int(x)
def msgrow(mid, deleted_ok=False):
    r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or (r['deleted'] and not deleted_ok): core.fail(404,'message not found')
    return r
def access_message(uid,r,write=False):
    c=core.get_channel(r['channel_id']); core.not_archived(c) if write else None
    core.need_access(uid,c['id'])
    return c
def command_of(raw):
    try:
        body=raw.decode() if isinstance(raw,(bytes,bytearray)) else raw
        if not isinstance(body,str) or not body.startswith('/') or body.startswith('//'): return (None,None)
        rest=body[1:]
        if not rest or rest[0].isspace(): return ('',rest.strip())
        parts=rest.split(None,1)
        return parts[0], (parts[1].strip() if len(parts)>1 else '')
    except Exception:
        return (None,None)

def command_response(c,uid,cmd,text):
    role=core.role_of(uid,c['workspace_id'])
    if cmd=='topic':
        if not core.is_ch_member(uid,c['id']) and role!='owner': core.fail(403,'forbidden')
        if len(text)>250: core.fail(400,'invalid topic')
        with core.tx() as x:
            x.execute('UPDATE channels SET topic=? WHERE id=?',(text,c['id']))
            nc=x.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone()
            core.emit(x,c['id'],'channel.updated',{'channel':core.channel_obj(nc)})
        return {'message':None,'channel':core.channel_obj(nc)}
    if cmd in ('archive','unarchive'):
        if role!='owner': core.fail(403,'forbidden')
        val=cmd=='archive'
        with core.tx() as x:
            x.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(val),c['id']))
            nc=x.execute('SELECT * FROM channels WHERE id=?',(c['id'],)).fetchone()
            if bool(c['is_archived'])!=val: core.emit(x,c['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_obj(nc)})
        return {'message':None,'channel':core.channel_obj(nc)}
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): core.fail(400,'invalid invite')
        u=core.db().execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not core.role_of(u['id'],c['workspace_id']): core.fail(400,'invalid invite')
        with core.tx() as x:
            if not core.is_ch_member(u['id'],c['id']):
                x.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(c['id'],u['id'],core.now()))
                core.emit(x,c['id'],'member.joined',{'user_id':u['id'],'user':core.user_obj(u)})
        return {'message':None,'channel':core.channel_obj(core.get_channel(c['id'])),'invited_user':core.user_obj(u)}
    core.fail(400,'unknown command')

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post(req):
    cid=int(req.match_info['id']); c=core.get_channel(cid); rawbody=None
    if c['is_archived']:
        try: rawbody=(await req.read())
        except Exception: rawbody=None
        try: cc=command_of(core.parse_body(rawbody).get('body',''))[0] if rawbody else None
        except Exception: cc=None
        if cc!='unarchive': core.fail(423,'channel archived')
    core.need_access(req['user']['id'],cid)
    b=core.parse_body(await req.read()); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    cmd,text=command_of(body)
    if cmd is not None:
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): core.fail(400,'unknown command')
        if c['is_archived'] and cmd!='unarchive': core.fail(423,'channel archived')
        if cmd in ('topic','invite','archive','unarchive'):
            return web.json_response(command_response(c,req['user']['id'],cmd,text),status=201)
        if cmd=='me' and not text: core.fail(400,'empty command')
        if cmd=='shrug': body=text+(' ' if text else '')+'¯\\_(ツ)_/¯'
    file_ids=b.get('file_ids')
    if file_ids is not None:
        if not isinstance(file_ids,list): core.fail(400,'invalid file_ids')
        seen_files=set()
        for fid in file_ids:
            original=fid; fid=core.as_id(fid)
            if fid is None or fid in seen_files or not core.db().execute('SELECT 1 FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,req['user']['id'])).fetchone(): core.fail(400,'invalid file')
            seen_files.add(fid)
    parent=b.get('parent_id')
    if parent is not None:
        pid=core.as_id(parent)
        if pid is None: core.fail(400,'invalid parent')
        p=core.db().execute('SELECT * FROM messages WHERE id=?',(pid,)).fetchone()
        if not p or p['deleted']: core.fail(404,'parent not found')
        if p['channel_id']!=cid: core.fail(400,'parent channel mismatch')
        parent=pid
    uid=req['user']['id']; t=core.now()
    with core.tx() as x:
        x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(cid,uid,body,parent,t))
        mid=x.execute('SELECT last_insert_rowid()').fetchone()[0]
        for pos,fid in enumerate(file_ids or []): x.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,core.as_id(fid)))
        core.resolve_mentions(x,body,uid,c['workspace_id'],cid,mid)
        r=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        frame=core.emit(x,cid,'message.reply' if parent is not None else 'message.created',{'message':core.message_obj(r),**({'parent_id':parent} if parent is not None else {})})
        x.execute('UPDATE messages SET event_id=? WHERE id=?',(frame['event_id'],mid))
    return web.json_response({'message':core.message_obj(r)},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def listing(req):
    cid=int(req.match_info['id']); core.need_access(req['user']['id'],cid); n=limit(req); last=core.dec_cursor(req.query.get('cursor',''),'messages')
    rows=core.db().execute('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 AND id<? ORDER BY id DESC LIMIT ?',(cid,last or 9223372036854775807,n+1)).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[core.message_obj(x) for x in rows],'next_cursor':core.enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    p=msgrow(int(req.match_info['id'])); core.need_access(req['user']['id'],p['channel_id']); n=limit(req); last=core.dec_cursor(req.query.get('cursor',''),'replies')
    rows=core.db().execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id ASC LIMIT ?',(p['id'],last,n+1)).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[core.message_obj(x) for x in rows],'next_cursor':core.enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    r=msgrow(int(req.match_info['id']),True); c=access_message(req['user']['id'],r,True)
    if r['deleted']: core.fail(409,'message deleted')
    if r['author_id']!=req['user']['id']: core.fail(403,'forbidden')
    b=core.parse_body(await req.read()); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    with core.tx() as x:
        t=core.now(); x.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,t,r['id']))
        x.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        core.resolve_mentions(x,body,r['author_id'],c['workspace_id'],c['id'],r['id'])
        nr=x.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); core.emit(x,c['id'],'message.updated',{'message':core.message_obj(nr)})
    return web.json_response({'message':core.message_obj(nr)})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    r=msgrow(int(req.match_info['id']),True); c=core.get_channel(r['channel_id']); core.not_archived(c)
    role=core.role_of(req['user']['id'],c['workspace_id'])
    if r['author_id']!=req['user']['id'] and role!='owner': core.fail(403,'forbidden')
    if not r['deleted']:
        with core.tx() as x:
            x.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
            core.emit(x,c['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':c['id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    r=msgrow(int(req.match_info['id'])); c=access_message(req['user']['id'],r,True); b=core.parse_body(await req.read()); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: core.fail(400,'invalid emoji')
    with core.tx() as x:
        before=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],emoji)).fetchone()
        x.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],req['user']['id'],emoji))
        rs=core.message_obj(x.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())['reactions']
        if not before: core.emit(x,c['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':rs})
    return web.json_response({'reactions':rs})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    r=msgrow(int(req.match_info['id'])); c=access_message(req['user']['id'],r,True); emoji=req.match_info['emoji']
    with core.tx() as x:
        had=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],emoji)).fetchone()
        x.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],emoji))
        rs=core.message_obj(x.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())['reactions']
        if had: core.emit(x,c['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':rs})
    return web.json_response({'reactions':rs})
import re
@routes.get('/api/search')
async def search(req):
    q=req.query.get('q','').strip()
    if not q: core.fail(400,'invalid query')
    n=limit(req); last=core.dec_cursor(req.query.get('cursor',''),'search'); uid=req['user']['id']; wid=req.query.get('workspace_id')
    if wid is not None and core.as_id(wid) is None: core.fail(400,'invalid workspace_id')
    rows=core.db().execute("SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\' AND m.id<? ORDER BY m.id DESC LIMIT ?",('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',last or 9223372036854775807,n+1)).fetchall()
    rows=[r for r in rows if core.can_access(uid,r['channel_id']) and (wid is None or core.get_channel(r['channel_id'])['workspace_id']==int(wid))]
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    r=msgrow(int(req.match_info['id'])); c=access_message(req['user']['id'],r,True)
    x=core.db().execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    if x: return web.json_response({'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
    t=core.now()
    with core.tx() as d: d.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],c['id'],req['user']['id'],t))
    return web.json_response({'pin':{'message_id':r['id'],'pinned_by':req['user']['id'],'pinned_at':t}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    r=msgrow(int(req.match_info['id'])); c=access_message(req['user']['id'],r,True)
    with core.tx() as d: d.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def pins(req):
    cid=int(req.match_info['id']); core.need_access(req['user']['id'],cid); n=limit(req); last=core.dec_cursor(req.query.get('cursor',''),'pins')
    rows=core.db().execute('SELECT * FROM pins WHERE channel_id=? AND id<? ORDER BY id DESC LIMIT ?',(cid,last or 9223372036854775807,n+1)).fetchall()
    rows=[x for x in rows if core.db().execute('SELECT 1 FROM messages WHERE id=? AND deleted=0',(x['message_id'],)).fetchone()]
    more=len(rows)>n; rows=rows[:n]
    out=[{'message':core.message_obj(msgrow(x['message_id'])),'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows]
    return web.json_response({'pins':out,'next_cursor':core.enc_cursor('pins',rows[-1]['id']) if more else None})

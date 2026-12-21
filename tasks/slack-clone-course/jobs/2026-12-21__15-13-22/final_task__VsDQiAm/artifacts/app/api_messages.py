from aiohttp import web
import sqlite3
import re
from core import db,tx,fail,parse_body,now,as_id,emit,get_channel,not_archived,need_access,message_obj,reactions_of,user_by_id,role_of,can_access,resolve_mentions,read_state,enc_cursor,dec_cursor,is_ch_member,channel_obj,user_obj
routes=web.RouteTableDef()
def lim(req):
    x=req.query.get('limit')
    if x in (None,''): return 50
    if not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def cursor(req,kind):
    from core import dec_cursor
    return dec_cursor(req.query.get('cursor'),kind)
def page(req,kind,reverse=False):
    return cursor(req,kind)

def command_of(raw):
    if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'):
        return (None,None)
    rest=raw[1:]
    if not rest or rest.startswith(' '):
        return ('', '')
    parts=rest.split(None,1)
    return (parts[0], parts[1].strip() if len(parts)>1 else '')

def add_channel_member(c, ch, uid):
    if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone():
        return False
    c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,now()))
    u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(u)})
    return True

def side_effect_command(c, ch, uid, command, text):
    if command=='me':
        if not text: fail(400,'/me requires text')
        return None
    if command=='shrug':
        return None
    if command=='topic':
        if not (is_ch_member(uid,ch['id']) or role_of(uid,ch['workspace_id'])=='owner'): fail(403,'forbidden')
        if len(text)>250: fail(400,'topic too long')
        c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
        fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        emit(c,ch['id'],'channel.updated',{'channel':channel_obj(fresh)})
        return {'message':None,'channel':channel_obj(fresh)}
    if command=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone(): fail(400,'invalid invite')
        add_channel_member(c,ch,u['id'])
        fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        return {'message':None,'channel':channel_obj(fresh),'invited_user':user_obj(u)}
    if command in ('archive','unarchive'):
        if role_of(uid,ch['workspace_id'])!='owner': fail(403,'forbidden')
        val=1 if command=='archive' else 0
        if bool(ch['is_archived'])!=bool(val):
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
            fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(fresh)})
        else: fresh=ch
        return {'message':None,'channel':channel_obj(fresh)}
    fail(400,'unknown command')
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(req):
    cid=int(req.match_info['id']); ch=get_channel(cid); b=await parse_body(req); body=b.get('body')
    cmd,text=command_of(body)
    if cmd!='unarchive': not_archived(ch)
    need_access(req['user']['id'],cid)
    file_ids=b.get('file_ids')
    if file_ids in (None,[]): file_ids=[]
    elif not isinstance(file_ids,list): fail(400,'invalid file_ids')
    else:
        seen=set()
        for fid in file_ids:
            x=as_id(fid)
            if x is None or x in seen: fail(400,'invalid file')
            seen.add(x)
            fr=db().execute('SELECT uploader_id,message_id FROM files WHERE id=?',(x,)).fetchone()
            if not fr or fr['uploader_id']!=req['user']['id'] or fr['message_id'] is not None: fail(400,'invalid file')
    if not isinstance(body,str) or (not body.strip() and cmd not in ('shrug','topic','archive','unarchive')): fail(400,'invalid body')
    if cmd in ('','unknown') or (cmd is not None and cmd not in ('me','shrug','topic','invite','archive','unarchive')): fail(400,'unknown command')
    if cmd=='me' and not text: fail(400,'/me requires text')
    if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    elif cmd in ('topic','invite','archive','unarchive'):
        with tx() as c: result=side_effect_command(c,ch,req['user']['id'],cmd,text)
        return web.json_response(result,status=201)
    parent=b.get('parent_id')
    if parent is not None:
        parent=as_id(parent)
        if parent is None: fail(400,'invalid parent')
        pr=db().execute('SELECT * FROM messages WHERE id=?',(parent,)).fetchone()
        if not pr or pr['deleted']: fail(404,'parent not found')
        if pr['channel_id']!=cid: fail(400,'parent channel mismatch')
    with tx() as c:
        t=now(); mid=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,req['user']['id'],body,parent,t)).lastrowid
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        ment=resolve_mentions(body,req['user']['id'],cid)
        for x in ment:c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,x))
        for pos,fid in enumerate(file_ids):
            c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,as_id(fid)))
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        m=message_obj(r); m['mentions']=ment
        kind='message.reply' if parent is not None else 'message.created'
        ev=emit(c,cid,kind,{'message':m,**({'parent_id':parent} if parent is not None else {})})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(ev['event_id'],mid))
    return web.json_response({'message':m},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(req):
    cid=int(req.match_info['id']); need_access(req['user']['id'],cid); n=lim(req); last=cursor(req,'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[cid]
    if last is not None:q+=' AND id<?';args.append(last)
    q+=' ORDER BY id DESC LIMIT ?';args.append(n+1)
    rows=db().execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    from core import enc_cursor
    return web.json_response({'messages':[message_obj(r) for r in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    pid=int(req.match_info['id']); p=db().execute('SELECT * FROM messages WHERE id=?',(pid,)).fetchone()
    if not p or p['deleted']: fail(404,'message not found')
    need_access(req['user']['id'],p['channel_id']); n=lim(req); last=cursor(req,'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';args=[pid]
    if last is not None:q+=' AND id>?';args.append(last)
    q+=' ORDER BY id ASC LIMIT ?';args.append(n+1)
    rows=db().execute(q,args).fetchall();more=len(rows)>n;rows=rows[:n]
    from core import enc_cursor
    return web.json_response({'replies':[message_obj(r) for r in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    mid=int(req.match_info['id']); r=db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: fail(404,'message not found')
    not_archived(get_channel(r['channel_id'])); need_access(req['user']['id'],r['channel_id'])
    if r['deleted']: fail(409,'deleted')
    if r['author_id']!=req['user']['id']: fail(403,'forbidden')
    b=await parse_body(req); body=b.get('body')
    if not isinstance(body,str) or not body.strip():fail(400,'invalid body')
    with tx() as c:
        t=now();c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,t,mid));c.execute('DELETE FROM mentions WHERE message_id=?',(mid,));
        ment=resolve_mentions(body,req['user']['id'],r['channel_id'])
        for x in ment:c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,x))
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();m=message_obj(r);m['mentions']=ment;emit(c,r['channel_id'],'message.updated',{'message':m})
    return web.json_response({'message':m})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    mid=int(req.match_info['id']);r=db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: fail(404,'message not found')
    not_archived(get_channel(r['channel_id']));need_access(req['user']['id'],r['channel_id'])
    if not r['deleted'] and r['author_id']!=req['user']['id'] and role_of(req['user']['id'],get_channel(r['channel_id'])['workspace_id'])!='owner':fail(403,'forbidden')
    if not r['deleted']:
        with tx() as c:
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,));emit(c,r['channel_id'],'message.deleted',{'message_id':mid,'parent_id':r['parent_id'],'message':{'id':mid,'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})

@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    mid=int(req.match_info['id'])
    r=db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(r['channel_id']); not_archived(ch); need_access(req['user']['id'],ch['id'])
    b=await parse_body(req); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
    with tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,req['user']['id'],emoji)).fetchone()
        if not exists:
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,req['user']['id'],emoji))
            emit(c,ch['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':req['user']['id'],'reactions':reactions_of(mid)})
    return web.json_response({'reactions':reactions_of(mid)})

@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    mid=int(req.match_info['id'])
    r=db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(r['channel_id']); not_archived(ch); need_access(req['user']['id'],ch['id'])
    emoji=req.match_info['emoji']
    with tx() as c:
        cur=c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,req['user']['id'],emoji))
        if cur.rowcount:
            rs=reactions_of(mid)
            emit(c,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':req['user']['id'],'reactions':rs})
    return web.json_response({'reactions':reactions_of(mid)})

@routes.get('/api/search')
async def search(req):
    q=req.query.get('q','').strip()
    if not q: fail(400,'query required')
    n=lim(req); last=dec_cursor(req.query.get('cursor'),'search')
    wid=req.query.get('workspace_id')
    if wid is not None and (not wid.isdigit() or int(wid)<1): fail(400,'invalid workspace_id')
    sql="SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\'"
    args=[('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')]
    if wid is not None:
        sql+=' AND c.workspace_id=?'; args.append(int(wid))
    sql+=' ORDER BY m.id DESC'
    rows=db().execute(sql,args).fetchall()
    rows=[r for r in rows if can_access_search(req['user']['id'],r['channel_id'])]
    if last is not None: rows=[r for r in rows if r['id']<last]
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[message_obj(r) for r in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more else None})
def can_access_search(uid,cid):
    from core import can_access
    try:return can_access(uid,cid)
    except:return False

@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    mid=int(req.match_info['id']); r=db().execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not r: fail(404,'message not found')
    ch=get_channel(r['channel_id']); not_archived(ch); need_access(req['user']['id'],ch['id'])
    old=db().execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    if old:return web.json_response({'pin':{'message_id':mid,'pinned_by':int(old['pinned_by']),'pinned_at':old['pinned_at']}})
    t=now()
    with tx() as c:c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(mid,ch['id'],req['user']['id'],t))
    return web.json_response({'pin':{'message_id':mid,'pinned_by':req['user']['id'],'pinned_at':t}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    mid=int(req.match_info['id']); r=db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(r['channel_id']); not_archived(ch); need_access(req['user']['id'],ch['id'])
    with tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(req):
    cid=int(req.match_info['id']); need_access(req['user']['id'],cid); n=lim(req); last=dec_cursor(req.query.get('cursor'),'pins')
    q='SELECT p.id AS pin_id,p.message_id,p.pinned_by,p.pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0';args=[cid]
    if last is not None:q+=' AND p.id<?';args.append(last)
    q+=' ORDER BY p.id DESC LIMIT ?';args.append(n+1)
    rows=db().execute(q,args).fetchall(); more=len(rows)>n;rows=rows[:n]
    items=[]
    for pr in rows:
        mr=db().execute('SELECT * FROM messages WHERE id=?',(pr['message_id'],)).fetchone()
        items.append({'message':message_obj(mr),'message_id':int(pr['message_id']),'pinned_by':int(pr['pinned_by']),'pinned_at':pr['pinned_at']})
    return web.json_response({'pins':items,'next_cursor':enc_cursor('pins',rows[-1]['pin_id']) if more else None})

from aiohttp import web
import core, sqlite3, json
routes=web.RouteTableDef()
def ch(c,cid):
    r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not r: core.fail(404,'channel not found')
    return r
def msg(c,mid):
    r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: core.fail(404,'message not found')
    return r
def lim(q):
    x=q.get('limit','50')
    if x=='': x='50'
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: core.fail(400,'invalid limit')
    return int(x)
def access(c,x,uid):
    core.not_archived(x); core.need_access(c,x,uid)
def reactions(c,mid):
    out=[]
    for r in c.execute('SELECT emoji FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(mid,)):
        ids=[x['user_id'] for x in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(mid,r['emoji']))]
        out.append({'emoji':r['emoji'],'count':len(ids),'user_ids':ids})
    return out
def command_of(raw):
    try:
        b=raw.decode() if isinstance(raw,(bytes,bytearray)) else raw
        if isinstance(b,str) and b.lstrip().startswith('{'):
            try:
                obj=json.loads(b)
                b=obj.get('body') if isinstance(obj,dict) else b
            except Exception:
                return (None,None)
        if not isinstance(b,str) or not b.startswith('/') or b.startswith('//'): return (None,None)
        part=b[1:]; m=__import__('re').match(r'(\S*)',part)
        cmd=m.group(1); text=part[len(cmd):].strip()
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): core.fail(400,'unknown command')
        return cmd,text
    except core.Failure: raise
    except Exception: return (None,None)
def command_result(c,x,uid,cmd,text):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],uid)).fetchone() and w['owner_id']!=uid: core.fail(403,'forbidden')
        if len(text)>250: core.fail(400,'invalid topic')
        with core.tx() as z:
            z.execute('UPDATE channels SET topic=? WHERE id=?',(text,x['id']))
            ch=z.execute('SELECT * FROM channels WHERE id=?',(x['id'],)).fetchone()
            core.emit(z,x['id'],'channel.updated',{'channel':core.channel_obj(ch)})
        return {'message':None,'channel':core.channel_obj(ch)}
    if cmd=='invite':
        if not __import__('re').fullmatch(r'@[A-Za-z0-9_]+',text): core.fail(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(x['workspace_id'],u['id'])).fetchone(): core.fail(400,'invalid invite')
        with core.tx() as z:
            added=z.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(x['id'],u['id'],core.now())).rowcount
            if added: core.emit(z,x['id'],'member.joined',{'user_id':u['id'],'user':core.user_obj(u)})
        return {'message':None,'channel':core.channel_obj(x),'invited_user':core.user_obj(u)}
    if cmd in ('archive','unarchive'):
        if w['owner_id']!=uid: core.fail(403,'forbidden')
        value=cmd=='archive'
        with core.tx() as z:
            changed=z.execute('UPDATE channels SET is_archived=? WHERE id=? AND is_archived!=?',(int(value),x['id'],int(value))).rowcount
            ch=z.execute('SELECT * FROM channels WHERE id=?',(x['id'],)).fetchone()
            if changed: core.emit(z,x['id'],'channel.archived' if value else 'channel.unarchived',{'channel':core.channel_obj(ch)})
        return {'message':None,'channel':core.channel_obj(ch)}
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post(req):
    c=core.db(); x=ch(c,int(req.match_info['id'])); raw=await req.read(); cmd,text=command_of(raw)
    if x['is_archived'] and cmd!='unarchive': core.fail(423,'channel is archived')
    core.need_access(c,x,req['user']['id'])
    b=core.parse_body(raw); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    cmd,text=command_of(raw)
    if cmd in ('topic','invite','archive','unarchive'):
        if cmd=='unarchive' and x['is_archived'] and x['workspace_id'] and c.execute('SELECT owner_id FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
        return web.json_response(command_result(c,x,req['user']['id'],cmd,text),status=201)
    if cmd=='me' and not text: core.fail(400,'empty command')
    if cmd=='shrug': body=text+(' ' if text else '')+'¯\\_(ツ)_/¯'
    parent=b.get('parent_id')
    if parent is not None:
        pid=core.as_id(parent)
        if pid is None: core.fail(400,'invalid parent_id')
        pp=msg(c,pid)
        if pp['channel_id']!=x['id']: core.fail(400,'parent in another channel')
        if pp['deleted']: core.fail(404,'parent not found')
        parent=pid
    files=b.get('file_ids') or []
    if not isinstance(files,list): core.fail(400,'invalid file_ids')
    file_ids=[]
    for rawfid in files:
        fid=core.as_id(rawfid)
        if fid is None or fid in file_ids or not c.execute('SELECT 1 FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,req['user']['id'])).fetchone(): core.fail(400,'invalid file')
        file_ids.append(fid)
    with core.tx() as z:
        cur=z.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(x['id'],req['user']['id'],body,parent,core.now())); mid=cur.lastrowid
        for pos,fid in enumerate(file_ids): z.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,fid))
        for muid in core.resolve_mentions(z,body,x['workspace_id'],x['id'],req['user']['id']): z.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,muid))
        r=z.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); mo=core.message_obj(z,r)
        eid,_=core.emit(z,x['id'],'message.reply' if parent is not None else 'message.created',{'message':mo,**({'parent_id':parent} if parent is not None else {})})
        z.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
    return web.json_response({'message':mo},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def listing(req):
    c=core.db(); x=ch(c,int(req.match_info['id'])); core.need_access(c,x,req['user']['id'])
    n=lim(req.query); last=core.dec_cursor(req.query.get('cursor'),'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[x['id']]
    if last is not None:q+=' AND id<?';args.append(last)
    q+=' ORDER BY id DESC LIMIT ?';args.append(n+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[core.message_obj(c,r) for r in rows],'next_cursor':core.enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    c=core.db(); p=msg(c,int(req.match_info['id']))
    if p['deleted']: core.fail(404,'message not found')
    x=ch(c,p['channel_id']); core.need_access(c,x,req['user']['id'])
    n=lim(req.query); last=core.dec_cursor(req.query.get('cursor'),'replies')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id=? AND deleted=0';args=[x['id'],p['id']]
    if last is not None:q+=' AND id>?';args.append(last)
    q+=' ORDER BY id ASC LIMIT ?';args.append(n+1)
    rows=c.execute(q,args).fetchall();more=len(rows)>n;rows=rows[:n]
    return web.json_response({'replies':[core.message_obj(c,r) for r in rows],'next_cursor':core.enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    c=core.db(); r=msg(c,int(req.match_info['id'])); x=ch(c,r['channel_id']); core.not_archived(x)
    if r['author_id']!=req['user']['id']: core.fail(403,'forbidden')
    if r['deleted']: core.fail(409,'message deleted')
    b=core.parse_body(await req.read()); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    with core.tx() as z:
        z.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,core.now(),r['id']))
        z.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        for muid in core.resolve_mentions(z,body,x['workspace_id'],x['id'],req['user']['id']): z.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],muid))
        rr=z.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); mo=core.message_obj(z,rr)
        core.emit(z,x['id'],'message.updated',{'message':mo})
    return web.json_response({'message':mo})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    c=core.db(); r=msg(c,int(req.match_info['id'])); x=ch(c,r['channel_id']); core.not_archived(x)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    if r['author_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
    if not r['deleted']:
        with core.tx() as z:
            z.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
            core.emit(z,x['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    c=core.db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: core.fail(404,'message not found')
    x=ch(c,r['channel_id']); core.not_archived(x); core.need_access(c,x,req['user']['id'])
    b=core.parse_body(await req.read()); e=b.get('emoji')
    if not isinstance(e,str) or not e: core.fail(400,'invalid emoji')
    with core.tx() as z:
        old=z.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e)).fetchone()
        if not old:
            z.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],req['user']['id'],e))
            core.emit(z,x['id'],'reaction.added',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':reactions(z,r['id'])})
        out=reactions(z,r['id'])
    return web.json_response({'reactions':out})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    c=core.db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: core.fail(404,'message not found')
    x=ch(c,r['channel_id']); core.not_archived(x); core.need_access(c,x,req['user']['id']); e=req.match_info['emoji']
    with core.tx() as z:
        old=z.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e)).fetchone()
        if old:
            z.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e))
            core.emit(z,x['id'],'reaction.removed',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':reactions(z,r['id'])})
        out=reactions(z,r['id'])
    return web.json_response({'reactions':out})
@routes.get('/api/search')
async def search(req):
    c=core.db(); q=req.query.get('q','').strip()
    if not q: core.fail(400,'query required')
    wid=req.query.get('workspace_id')
    if wid is not None:
        wid=core.as_id(wid)
        if wid is None: core.fail(400,'invalid workspace_id')
        if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,req['user']['id'])).fetchone(): return web.json_response({'results':[],'next_cursor':None})
    n=lim(req.query); last=core.dec_cursor(req.query.get('cursor'),'search')
    rows=[]
    for r in c.execute('SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ESCAPE "\\" ORDER BY id DESC',(('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',))):
        x=ch(c,r['channel_id'])
        if (wid is None or x['workspace_id']==wid) and core.can_access(c,x,req['user']['id']): rows.append(r)
    if last is not None: rows=[r for r in rows if r['id']<last]
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[core.message_obj(c,r) for r in rows],'next_cursor':core.enc_cursor('search',rows[-1]['id']) if more else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    c=core.db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: core.fail(404,'message not found')
    x=ch(c,r['channel_id']); core.not_archived(x); core.need_access(c,x,req['user']['id'])
    old=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    if old: return web.json_response({'pin':{'message_id':old['message_id'],'pinned_by':old['pinned_by'],'pinned_at':old['pinned_at']}})
    t=core.now()
    with core.tx() as z:z.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],x['id'],req['user']['id'],t))
    return web.json_response({'pin':{'message_id':r['id'],'pinned_by':req['user']['id'],'pinned_at':t}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    c=core.db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: core.fail(404,'message not found')
    x=ch(c,r['channel_id']); core.not_archived(x); core.need_access(c,x,req['user']['id'])
    with core.tx() as z:z.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def pins(req):
    c=core.db(); x=ch(c,int(req.match_info['id'])); core.need_access(c,x,req['user']['id'])
    n=lim(req.query); last=core.dec_cursor(req.query.get('cursor'),'pins')
    q='SELECT p.id AS pin_row_id,p.message_id,p.channel_id,p.pinned_by,p.pinned_at,m.id,m.channel_id,m.author_id,m.body,m.parent_id,m.event_id,m.created_at,m.edited_at,m.deleted FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'; a=[x['id']]
    if last is not None:q+=' AND p.id<?';a.append(last)
    q+=' ORDER BY p.id DESC LIMIT ?';a.append(n+1)
    rows=c.execute(q,a).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[{'message':core.message_obj(c,r),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at'],'message_id':r['message_id']} for r in rows]
    return web.json_response({'pins':out,'next_cursor':core.enc_cursor('pins',rows[-1]['pin_row_id']) if more else None})

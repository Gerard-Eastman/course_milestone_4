from aiohttp import web
import json,re
from core import *
routes=web.RouteTableDef()

def command_of(raw):
    try:
        if isinstance(raw,bytes): raw=raw.decode()
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        m=re.match(r'^/([^\s]*)(?:\s+(.*))?$',raw,re.S)
        if not m: return (None,None)
        cmd=m.group(1); text=(m.group(2) or '').strip()
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): return (cmd,text)
        return (cmd,text)
    except Exception: return (None,None)
def side_effect_command(c,ch,uid,cmd,text):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not is_ch_member(c,ch['id'],uid) and w['owner_id']!=uid: fail(403,'forbidden')
        if len(text)>250: fail(400,'invalid topic')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(ch)})
        return web.json_response({'message':None,'channel':channel_obj(ch)},status=201)
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone(): fail(400,'invalid invite')
        with tx(c):
            q=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],u['id'],now()))
            if q.rowcount:
                emit(c,ch['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return web.json_response({'message':None,'channel':channel_obj(ch),'invited_user':user_obj(u)},status=201)
    if cmd in ('archive','unarchive'):
        if w['owner_id']!=uid: fail(403,'forbidden')
        want=cmd=='archive'
        if bool(ch['is_archived'])!=want:
            with tx(c):
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(want),ch['id']))
                ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                emit(c,ch['id'],'channel.archived' if want else 'channel.unarchived',{'channel':channel_obj(ch)})
        return web.json_response({'message':None,'channel':channel_obj(ch)},status=201)
    return None
def lim(req):
    x=req.query.get('limit','50')
    if x=='': x='50'
    if not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def page(req,name,reverse=False):
    return lim(req),dec_cursor(req.query.get('cursor'),name)
def msg(c,mid):
    r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not r: fail(404,'unknown message')
    return r
def reactions(c,mid):
    rows=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()
    out=[]
    for r in rows:
        x=next((z for z in out if z['emoji']==r['emoji']),None)
        if not x: x={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(x)
        x['count']+=1; x['user_ids'].append(r['user_id'])
    return out
def post_obj(c,r):
    x=message_obj(c,r); x.pop('event_id',None); x['reactions']=reactions(c,r['id']); x['mentions']=[z['user_id'] for z in c.execute('SELECT user_id FROM mentions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()]
    return x
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); b=await parse_body(req); body=b.get('body'); cmd,text=command_of(body) if isinstance(body,str) else (None,None)
    if ch['is_archived'] and cmd!='unarchive': c.close(); fail(423,'channel is archived')
    if cmd=='unarchive' and ch['is_archived']:
        if c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['owner_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    else: need_access(c,ch,req['user']['id'])
    if not isinstance(body,str) or not body.strip(): c.close(); fail(400,'invalid body')
    if isinstance(body,str) and body.startswith('/') and not body.startswith('//') and cmd not in ('me','shrug','topic','invite','archive','unarchive'):
        c.close(); fail(400,'unknown command')
    if cmd=='me' and not text: c.close(); fail(400,'missing text')
    if cmd=='shrug': body=text+' ¯\\_(ツ)_/¯' if text else '¯\\_(ツ)_/¯'
    if cmd in ('topic','invite','archive','unarchive'):
        out=side_effect_command(c,ch,req['user']['id'],cmd,text); c.close(); return out
    parent=b.get('parent_id'); pid=None
    if parent is not None:
        pid=as_id(parent)
        if pid is None: c.close(); fail(400,'invalid parent')
        pr=msg(c,pid)
        if pr['deleted']: c.close(); fail(404,'unknown parent')
        if pr['channel_id']!=ch['id']: c.close(); fail(400,'parent channel mismatch')
    fids=b.get('file_ids')
    if fids is None: fids=[]
    if not isinstance(fids,list) or len(fids)!=len(set(str(x) for x in fids)): c.close(); fail(400,'invalid files')
    fidnums=[]
    for fv in fids:
        fi=as_id(fv)
        if fi is None: c.close(); fail(400,'invalid files')
        fidnums.append(fi)
    if fidnums:
        qs=','.join('?' for _ in fidnums)
        fs=c.execute('SELECT * FROM files WHERE id IN ('+qs+')',(fidnums)).fetchall()
        if len(fs)!=len(fidnums) or any(x['uploader_id']!=req['user']['id'] or x['message_id'] is not None for x in fs): c.close(); fail(400,'invalid files')
    uid=req['user']['id']; t=now()
    with tx(c):
        r=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(ch['id'],uid,body,pid,t)); mid=r.lastrowid
        for mention in resolve_mentions(c,body,ch['id'],uid): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,mention))
        for pos,fid in enumerate(fidnums): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,fid))
        kind='message.reply' if pid is not None else 'message.created'
        eid=head(c,ch['id'])+1
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
        mr=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        mo=post_obj(c,mr)
        fields={'message':mo}
        if pid is not None: fields['parent_id']=pid
        emit(c,ch['id'],kind,fields)
    c.close()
    return web.json_response({'message':mo},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id']); n,last=page(req,'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[ch['id']]
    if last is not None: q+=' AND id<?'; args.append(last)
    rows=c.execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out={'messages':[post_obj(c,r) for r in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None}; c.close(); return web.json_response(out)
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def list_replies(req):
    c=db(); parent=msg(c,int(req.match_info['id']))
    if parent['deleted']: c.close(); fail(404,'unknown message')
    ch=get_channel(c,parent['channel_id']); need_access(c,ch,req['user']['id']); n,last=page(req,'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[parent['id']]
    if last is not None: q+=' AND id>?'; args.append(last)
    rows=c.execute(q+' ORDER BY id ASC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out={'replies':[post_obj(c,r) for r in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None}; c.close(); return web.json_response(out)
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    c=db(); r=msg(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    if r['author_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    if r['deleted']: c.close(); fail(409,'deleted message')
    b=await parse_body(req); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): c.close(); fail(400,'invalid body')
    with tx(c):
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,now(),r['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],))
        for mention in resolve_mentions(c,body,ch['id'],req['user']['id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],mention))
        r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); emit(c,ch['id'],'message.updated',{'message':post_obj(c,r)})
    r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); out=post_obj(c,r); c.close(); return web.json_response({'message':out})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    c=db(); r=msg(c,int(req.match_info['id'])); ch=get_channel(c,r['channel_id']); not_archived(ch)
    owner=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['owner_id']
    if r['author_id']!=req['user']['id'] and owner!=req['user']['id']: c.close(); fail(403,'forbidden')
    if not r['deleted']:
        with tx(c):
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
            scrub_events(c,r)
            emit(c,ch['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    c.close(); return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    c=db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: c.close(); fail(404,'unknown message')
    ch=get_channel(c,r['channel_id']); not_archived(ch); need_access(c,ch,req['user']['id']); b=await parse_body(req); e=b.get('emoji')
    if not isinstance(e,str) or not e: c.close(); fail(400,'invalid emoji')
    old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e)).fetchone()
    with tx(c):
        if not old:
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],req['user']['id'],e)); emit(c,ch['id'],'reaction.added',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':reactions(c,r['id'])})
    out=reactions(c,r['id']); c.close(); return web.json_response({'reactions':out})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    c=db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: c.close(); fail(404,'unknown message')
    ch=get_channel(c,r['channel_id']); not_archived(ch); need_access(c,ch,req['user']['id']); e=req.match_info['emoji']
    old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e)).fetchone()
    with tx(c):
        if old:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],req['user']['id'],e)); emit(c,ch['id'],'reaction.removed',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':reactions(c,r['id'])})
    out=reactions(c,r['id']); c.close(); return web.json_response({'reactions':out})

@routes.get('/api/search')
async def search(req):
    c=db(); q=req.query.get('q','').strip()
    if not q: c.close(); fail(400,'invalid query')
    wid=req.query.get('workspace_id')
    if wid is not None:
        wid=as_id(wid)
        if wid is None: c.close(); fail(400,'invalid workspace_id')
        if not role_of(c,wid,req['user']['id']): c.close(); return web.json_response({'results':[],'next_cursor':None})
    n,last=page(req,'search'); args=[]; sql="SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\'"
    args.append('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
    rows=c.execute("SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\'"+(" AND ch.workspace_id=?" if wid is not None else "")+" ORDER BY m.id DESC",args+(([wid] if wid is not None else []))).fetchall()
    rows=[r for r in rows if can_access(c,c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone(),req['user']['id'])]
    if last is not None: rows=[r for r in rows if r['id']<last]
    more=len(rows)>n; rows=rows[:n]; out={'results':[post_obj(c,r) for r in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more else None}; c.close(); return web.json_response(out)
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    c=db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: c.close(); fail(404,'unknown message')
    ch=get_channel(c,r['channel_id']); not_archived(ch); need_access(c,ch,req['user']['id'])
    old=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    if not old:
        with tx(c): c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],ch['id'],req['user']['id'],now()))
        old=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
    out={'message_id':old['message_id'],'pinned_by':old['pinned_by'],'pinned_at':old['pinned_at']}; c.close(); return web.json_response({'pin':out})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    c=db(); r=msg(c,int(req.match_info['id']))
    if r['deleted']: c.close(); fail(404,'unknown message')
    ch=get_channel(c,r['channel_id']); not_archived(ch); need_access(c,ch,req['user']['id'])
    with tx(c): c.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
    c.close(); return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id']); n,last=page(req,'pins')
    sql='SELECT p.id AS pin_row,p.message_id,p.pinned_by,p.pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'; args=[ch['id']]
    if last is not None: sql+=' AND p.id<?'; args.append(last)
    rows=c.execute(sql+' ORDER BY p.id DESC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for x in rows:
        mr=c.execute('SELECT * FROM messages WHERE id=?',(x['message_id'],)).fetchone()
        out.append({'message':post_obj(c,mr),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at'],'message_id':x['message_id']})
    result={'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['pin_row']) if more else None}; c.close(); return web.json_response(result)

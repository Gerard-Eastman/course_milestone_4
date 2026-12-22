from aiohttp import web
import core
routes=web.RouteTableDef()
def limit_cursor(q,kind):
    raw=q.get('limit')
    if raw in (None,''): n=50
    elif not raw.isdigit() or not 1<=int(raw)<=200: core.fail(400,'invalid limit')
    else: n=int(raw)
    return n,core.dec_cursor(q.get('cursor'),kind)
def msgrow(mid):
    r=core.CONN.execute('select * from messages where id=?',(mid,)).fetchone()
    if not r: core.fail(404,'message not found')
    return r
def active(mid):
    r=msgrow(mid)
    if r['deleted']: core.fail(404,'message not found')
    return r
def reactions(mid):
    rows=core.CONN.execute('select emoji,user_id from reactions where message_id=? order by rowid',(mid,)).fetchall()
    out=[]
    for r in rows:
        x=next((z for z in out if z['emoji']==r['emoji']),None)
        if x is None: x={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(x)
        x['count']+=1; x['user_ids'].append(int(r['user_id']))
    return out
def frame_message(r):
    return core.message_obj(r)
@routes.post('/api/channels/{id}/messages')
async def post_message(request):
    cid=core.as_id(request.match_info['id']); c=core.get_channel(cid)
    b=core.parse_body(await request.read()); body=b.get('body')
    cmd,text=command_of(body) if isinstance(body,str) else (None,None)
    if c['is_archived'] and cmd!='unarchive': core.fail(423,'channel archived')
    if cmd=='unarchive' and (not core.CONN.execute('select 1 from workspaces where id=? and owner_id=?',(c['workspace_id'],request['user']['id'])).fetchone()): core.fail(403,'forbidden')
    core.need_access(request['user']['id'],cid)
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    if cmd in ('topic','invite','archive','unarchive'):
        return await side_effect_command(c,request['user']['id'],cmd,text)
    if cmd=='me':
        if not text: core.fail(400,'empty me')
    elif cmd=='shrug':
        body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    file_ids=b.get('file_ids')
    if file_ids is None: file_ids=[]
    if not isinstance(file_ids,list): core.fail(400,'invalid file_ids')
    file_rows=[]
    seen=set()
    for raw_fid in file_ids:
        fid=core.as_id(raw_fid)
        if fid is None or fid in seen: core.fail(400,'invalid file')
        seen.add(fid)
        fr=core.CONN.execute('select * from files where id=? and uploader_id=? and message_id is null',(fid,request['user']['id'])).fetchone()
        if not fr: core.fail(400,'invalid file')
        file_rows.append(fr)
    parent=b.get('parent_id')
    if parent is not None:
        parent=core.as_id(parent)
        if parent is None: core.fail(400,'invalid parent_id')
        p=active(parent)
        if p['channel_id']!=cid: core.fail(400,'parent channel mismatch')
    t=core.now(); uid=request['user']['id']; mentions=core.resolve_mentions(body,c,uid)
    with core.tx():
        x=core.CONN.execute('insert into messages(channel_id,author_id,body,parent_id,event_id,created_at,edited_at,deleted) values(?,?,?,?,?,?,?,0)',(cid,uid,body,parent,0,t,None))
        mid=x.lastrowid
        for mention_uid in mentions: core.CONN.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,mention_uid))
        for pos,fr in enumerate(file_rows): core.CONN.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fr['id']))
        eid=core.head(cid)+1
        core.CONN.execute('update messages set event_id=? where id=?',(eid,mid))
        r=core.CONN.execute('select * from messages where id=?',(mid,)).fetchone()
        kind='message.reply' if parent is not None else 'message.created'
        core.mark_emitted()
        frame={'type':kind,'event_id':eid,'channel_id':cid,'message':core.message_obj(r)}
        if parent is not None: frame['parent_id']=parent
        core.CONN.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,eid,kind,__import__('json').dumps(frame)))
    return web.json_response({'message':core.message_obj(r)},status=201)
@routes.get('/api/channels/{id}/messages')
async def list_messages(request):
    cid=core.as_id(request.match_info['id']); c=core.get_channel(cid); core.need_access(request['user']['id'],cid)
    n,last=limit_cursor(request.query,'messages')
    sql='select * from messages where channel_id=? and parent_id is null and deleted=0'
    args=[cid]
    if last is not None: sql+=' and id<?'; args.append(last)
    rows=core.CONN.execute(sql+' order by id desc limit ?',args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id}/replies')
async def list_replies(request):
    parent=core.as_id(request.match_info['id']); p=active(parent); core.need_access(request['user']['id'],p['channel_id'])
    n,last=limit_cursor(request.query,'replies'); sql='select * from messages where channel_id=? and parent_id=? and deleted=0'; args=[p['channel_id'],parent]
    if last is not None: sql+=' and id>?'; args.append(last)
    rows=core.CONN.execute(sql+' order by id asc limit ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id}')
async def edit_message(request):
    r=msgrow(core.as_id(request.match_info['id']))
    if r['deleted']: core.fail(409,'message deleted')
    c=core.get_channel(r['channel_id'])
    if c['is_archived']: core.fail(423,'channel archived')
    core.need_access(request['user']['id'],c['id'])
    if r['author_id']!=request['user']['id']: core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
    edited=core.now(); mentions=core.resolve_mentions(body,c,r['author_id'])
    with core.tx():
        core.CONN.execute('update messages set body=?,edited_at=? where id=?',(body,edited,r['id']))
        core.CONN.execute('delete from mentions where message_id=?',(r['id'],))
        for mention_uid in mentions: core.CONN.execute('insert into mentions(message_id,user_id) values(?,?)',(r['id'],mention_uid))
        rr=core.CONN.execute('select * from messages where id=?',(r['id'],)).fetchone()
        core.emit(c['id'],'message.updated',{'message':core.message_obj(rr)})
    return web.json_response({'message':core.message_obj(rr)})
@routes.delete('/api/messages/{id}')
async def delete_message(request):
    r=msgrow(core.as_id(request.match_info['id'])); c=core.get_channel(r['channel_id'])
    if c['is_archived']: core.fail(423,'channel archived')
    core.need_access(request['user']['id'],c['id'])
    owner=core.CONN.execute('select owner_id from workspaces where id=?',(c['workspace_id'],)).fetchone()['owner_id']
    if r['author_id']!=request['user']['id'] and owner!=request['user']['id']: core.fail(403,'forbidden')
    if not r['deleted']:
        with core.tx():
            core.CONN.execute('update messages set deleted=1 where id=?',(r['id'],))
            core.scrub_events(c,r)
            core.emit(c['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':c['id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})
@routes.post('/api/messages/{id}/reactions')
async def add_reaction(request):
    r=active(core.as_id(request.match_info['id'])); c=core.get_channel(r['channel_id'])
    if c['is_archived']: core.fail(423,'channel archived')
    core.need_access(request['user']['id'],c['id']); b=core.parse_body(await request.read()); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: core.fail(400,'invalid emoji')
    uid=request['user']['id']; new=not core.CONN.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],uid,emoji)).fetchone()
    with core.tx():
        if new: core.CONN.execute('insert into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],uid,emoji))
        if new: core.emit(c['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':uid,'reactions':reactions(r['id'])})
    return web.json_response({'reactions':reactions(r['id'])})
@routes.delete('/api/messages/{id}/reactions/{emoji}')
async def remove_reaction(request):
    r=active(core.as_id(request.match_info['id'])); c=core.get_channel(r['channel_id'])
    if c['is_archived']: core.fail(423,'channel archived')
    core.need_access(request['user']['id'],c['id']); emoji=request.match_info['emoji']; uid=request['user']['id']
    found=core.CONN.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],uid,emoji)).fetchone()
    with core.tx():
        if found:
            core.CONN.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],uid,emoji))
            core.emit(c['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':uid,'reactions':reactions(r['id'])})
    return web.json_response({'reactions':reactions(r['id'])})
@routes.get('/api/search')
async def search(request):
    q=request.query.get('q','')
    if not isinstance(q,str) or not q.strip(): core.fail(400,'invalid q')
    wid=request.query.get('workspace_id')
    if wid is not None:
        wid=core.as_id(wid)
        if wid is None: core.fail(400,'invalid workspace_id')
    n,last=limit_cursor(request.query,'search')
    rows=core.CONN.execute('select m.* from messages m where m.deleted=0 order by m.id desc').fetchall()
    out=[]
    needle=q.strip().lower()
    for r in rows:
        if last is not None and r['id']>=last: continue
        if needle not in r['body'].lower(): continue
        c=core.get_channel(r['channel_id'])
        if wid is not None and c['workspace_id']!=wid: continue
        try: core.need_access(request['user']['id'],c['id'])
        except core.Failure: continue
        out.append(r)
        if len(out)>=n+1: break
    more=len(out)>n; out=out[:n]
    return web.json_response({'results':[core.message_obj(x) for x in out],'next_cursor':core.enc_cursor('search',out[-1]['id']) if more else None})
@routes.post('/api/messages/{id}/pin')
async def pin(request):
    r=active(core.as_id(request.match_info['id'])); c=core.get_channel(r['channel_id'])
    if c['is_archived']: core.fail(423,'channel archived')
    core.need_access(request['user']['id'],c['id'])
    x=core.CONN.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    if x is None:
        with core.tx(): core.CONN.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],c['id'],request['user']['id'],core.now()))
        x=core.CONN.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    return web.json_response({'pin':{'message_id':int(x['message_id']),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at']}})
@routes.delete('/api/messages/{id}/pin')
async def unpin(request):
    r=active(core.as_id(request.match_info['id'])); c=core.get_channel(r['channel_id'])
    if c['is_archived']: core.fail(423,'channel archived')
    core.need_access(request['user']['id'],c['id'])
    with core.tx(): core.CONN.execute('delete from pins where message_id=?',(r['id'],))
    return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id}/pins')
async def list_pins(request):
    cid=core.as_id(request.match_info['id']); core.need_access(request['user']['id'],cid)
    n,last=limit_cursor(request.query,'pins')
    sql='select * from pins where channel_id=?'; args=[cid]
    if last is not None: sql+=' and id<?'; args.append(last)
    ps=core.CONN.execute(sql+' order by id desc limit ?',args+[n+1]).fetchall()
    more=len(ps)>n; ps=ps[:n]; vals=[]
    for p in ps:
        m=core.CONN.execute('select * from messages where id=? and deleted=0',(p['message_id'],)).fetchone()
        if m is not None: vals.append({'message':core.message_obj(m),'pinned_by':int(p['pinned_by']),'pinned_at':p['pinned_at'],'message_id':int(p['message_id'])})
    return web.json_response({'pins':vals,'next_cursor':core.enc_cursor('pins',ps[-1]['id']) if more and ps else None})
def command_of(raw):
    try:
        if isinstance(raw,bytes): raw=raw.decode()
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return None,None
        i=1
        while i<len(raw) and not raw[i].isspace(): i+=1
        cmd=raw[1:i]; text=raw[i:].strip()
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): core.fail(400,'unknown command')
        return cmd,text
    except core.Failure: raise
    except Exception: return None,None
async def side_effect_command(c,caller,cmd,text):
    w=core.CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not core.is_ch_member(caller,c['id']) and (not w or w['owner_id']!=caller): core.fail(403,'forbidden')
        if len(text)>250: core.fail(400,'invalid topic')
        with core.tx():
            core.CONN.execute('update channels set topic=? where id=?',(text,c['id']))
            core.emit(c['id'],'channel.updated',{'channel':core.channel_obj(core.get_channel(c['id']))})
        return web.json_response({'message':None,'channel':core.channel_obj(core.get_channel(c['id']))},status=201)
    if cmd=='invite':
        if not text.startswith('@') or len(text)<2 or not text[1:].replace('_','a').isalnum(): core.fail(400,'invalid invite')
        u=core.CONN.execute('select * from users where username=?',(text[1:],)).fetchone()
        if not u or not core.role_of(u['id'],c['workspace_id']): core.fail(400,'invalid invite')
        if not core.is_ch_member(u['id'],c['id']):
            with core.tx():
                core.CONN.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(c['id'],u['id'],core.now()))
                core.emit(c['id'],'member.joined',{'user_id':u['id'],'user':core.user_obj(u)})
        return web.json_response({'message':None,'channel':core.channel_obj(core.get_channel(c['id'])),'invited_user':core.user_obj(u)},status=201)
    if cmd in ('archive','unarchive'):
        if not w or w['owner_id']!=caller: core.fail(403,'forbidden')
        want=cmd=='archive'
        if bool(c['is_archived'])!=want:
            with core.tx():
                core.CONN.execute('update channels set is_archived=? where id=?',(int(want),c['id']))
                core.emit(c['id'],'channel.archived' if want else 'channel.unarchived',{'channel':core.channel_obj(core.get_channel(c['id']))})
        return web.json_response({'message':None,'channel':core.channel_obj(core.get_channel(c['id']))},status=201)
def _command_adjust(body):
    cmd,text=command_of(body)
    if cmd=='me':
        if not text: core.fail(400,'empty me')
        return body,cmd,text
    if cmd=='shrug':
        return (text+' ' if text else '')+'¯\\_(ツ)_/¯',None,None
    if cmd in ('topic','invite','archive','unarchive'): return body,cmd,text
    return body,None,None

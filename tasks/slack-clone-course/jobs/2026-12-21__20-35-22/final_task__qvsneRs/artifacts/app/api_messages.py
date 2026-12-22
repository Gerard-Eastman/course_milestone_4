import re,json
from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,emit,enc_cursor,dec_cursor,message_obj,need_access,not_archived,can_access,read_state,user_obj
from api_channels import ch
routes=web.RouteTableDef()
def lim(q):
    x=q.get('limit','50')
    if x=='': x='50'
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def msg(c,mid):
    r=c.execute('select * from messages where id=?',(mid,)).fetchone()
    if not r: fail(404,'message not found')
    return r
def reactions(c,mid):
    out=[]
    rows=c.execute('select emoji from reactions where message_id=? group by emoji order by min(rowid)',(mid,)).fetchall()
    for r in rows:
        ids=[x['user_id'] for x in c.execute('select user_id from reactions where message_id=? and emoji=? order by rowid',(mid,r['emoji']))]
        out.append({'emoji':r['emoji'],'count':len(ids),'user_ids':ids})
    return out
def access_message(c,r,uid):
    x=ch(c,r['channel_id']); need_access(c,x,uid); return x
def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        rest=raw[1:]
        if not rest or rest[0].isspace(): return ('',None)
        parts=rest.split(None,1)
        cmd=parts[0]
        text=parts[1].strip() if len(parts)>1 else ''
        return cmd,text
    except Exception:
        return (None,None)
def side_effect_command(c,x,uid,cmd,text):
    w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
    role=__import__('core').role_of(c,x['workspace_id'],uid)
    if cmd=='topic':
        if not __import__('core').is_ch_member(c,x['id'],uid) and w['owner_id']!=uid: fail(403,'forbidden')
        if len(text)>250: fail(400,'invalid topic')
        with tx(c):
            c.execute('update channels set topic=? where id=?',(text,x['id']))
            ch2=c.execute('select * from channels where id=?',(x['id'],)).fetchone()
            emit(c,x['id'],'channel.updated',{'channel':__import__('core').channel_obj(ch2)})
        return {'message':None,'channel':__import__('core').channel_obj(ch2)}
    if cmd=='archive' or cmd=='unarchive':
        if w['owner_id']!=uid: fail(403,'forbidden')
        want=cmd=='archive'
        if bool(x['is_archived'])!=want:
            with tx(c):
                c.execute('update channels set is_archived=? where id=?',(int(want),x['id']))
                ch2=c.execute('select * from channels where id=?',(x['id'],)).fetchone()
                emit(c,x['id'],'channel.archived' if want else 'channel.unarchived',{'channel':__import__('core').channel_obj(ch2)})
        else: ch2=x
        return {'message':None,'channel':__import__('core').channel_obj(ch2)}
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]{1,64}',text): fail(400,'invalid invite')
        u=c.execute('select * from users where username=?',(text[1:],)).fetchone()
        if not u or __import__('core').role_of(c,x['workspace_id'],u['id']) is None: fail(400,'invalid invite')
        if not __import__('core').is_ch_member(c,x['id'],u['id']):
            with tx(c):
                c.execute('insert into channel_members values(?,?,?)',(x['id'],u['id'],now()))
                emit(c,x['id'],'member.joined',{'user_id':u['id'],'user':__import__('core').user_obj(u)})
        return {'message':None,'channel':__import__('core').channel_obj(x),'invited_user':__import__('core').user_obj(u)}
    fail(400,'unknown command')
@routes.post('/api/channels/{id}/messages')
async def post(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid)
        b=parse_body(await request.read()); body=b.get('body')
        cmd,ctext=command_of(body) if isinstance(body,str) else (None,None)
        if x['is_archived'] and not (cmd=='unarchive'):
            not_archived(x)
        if cmd=='unarchive' and x['is_archived']:
            owner=c.execute('select owner_id from workspaces where id=?',(x['workspace_id'],)).fetchone()
            if not owner or owner['owner_id']!=request['user']['id']: fail(403,'forbidden')
        else:
            need_access(c,x,request['user']['id'])
        if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')

        if cmd is not None:
            if cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
            if x['is_archived'] and cmd!='unarchive':
                if cmd in ('archive','topic','invite'): fail(423,'channel is archived')
            if cmd in ('topic','invite','archive','unarchive'):
                need_access(c,x,request['user']['id']) if cmd=='unarchive' and x['is_archived'] and c.execute('select owner_id from workspaces where id=?',(x['workspace_id'],)).fetchone()['owner_id']!=request['user']['id'] else None
                return web.json_response(side_effect_command(c,x,request['user']['id'],cmd,ctext),status=201)
            if cmd=='me' and not ctext: fail(400,'text required')
            if cmd=='shrug': body=ctext+' ¯\\_(ツ)_/¯' if ctext else '¯\\_(ツ)_/¯'
        file_ids=b.get('file_ids')
        if file_ids is None: file_ids=[]
        if not isinstance(file_ids,list) or any(as_id(z) is None for z in file_ids): fail(400,'invalid files')
        file_ids=[as_id(z) for z in file_ids]
        if len(set(file_ids))!=len(file_ids): fail(400,'invalid files')
        for fid in file_ids:
            fr=c.execute('select * from files where id=? and uploader_id=?',(fid,request['user']['id'])).fetchone()
            if not fr or fr['message_id'] is not None: fail(400,'invalid files')
        parent=b.get('parent_id')
        if parent is not None:
            parent=as_id(parent)
            if parent is None: fail(400,'invalid parent')
            p=msg(c,parent)
            if p['deleted']: fail(404,'parent not found')
            if p['channel_id']!=cid: fail(400,'parent channel mismatch')
        t=now()
        with tx(c):
            c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(cid,request['user']['id'],body,parent,t))
            mid=c.execute('select last_insert_rowid()').fetchone()[0]
            for pos,fid in enumerate(file_ids): c.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fid))
            mids=__import__('core').resolve_mentions(c,body,request['user']['id'],cid,x['workspace_id'])
            for muid in mids: c.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,muid))
            kind='message.reply' if parent is not None else 'message.created'
            eid=__import__('core').head(c,cid)+1
            c.execute('update messages set event_id=? where id=?',(eid,mid))
            r=c.execute('select * from messages where id=?',(mid,)).fetchone()
            eid,payload=emit(c,cid,kind,{'message':message_obj(c,r),**({'parent_id':parent} if parent is not None else {})})
        return web.json_response({'message':message_obj(c,r)},status=201)
    finally:c.close()
@routes.get('/api/channels/{id}/messages')
async def listing(request):
    cid=as_id(request.match_info['id']); c=db()
    try:
        x=ch(c,cid); need_access(c,x,request['user']['id']); n=lim(request.query); last=dec_cursor(request.query.get('cursor'),'messages')
        rows=c.execute('select * from messages where channel_id=? and parent_id is null and deleted=0 and id<? order by id desc limit ?', (cid,last if last else 9223372036854775807,n+1)).fetchall()
        more=len(rows)>n; rows=rows[:n]
        return web.json_response({'messages':[message_obj(c,r) for r in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})
    finally:c.close()
@routes.get('/api/messages/{id}/replies')
async def replies(request):
    mid=as_id(request.match_info['id']); c=db()
    try:
        p=msg(c,mid)
        if p['deleted']: fail(404,'message not found')
        x=ch(c,p['channel_id']); need_access(c,x,request['user']['id']); n=lim(request.query); last=dec_cursor(request.query.get('cursor'),'replies')
        rows=c.execute('select * from messages where parent_id=? and deleted=0 and id>? order by id asc limit ?',(mid,last,n+1)).fetchall()
        more=len(rows)>n; rows=rows[:n]
        return web.json_response({'replies':[message_obj(c,r) for r in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})
    finally:c.close()
@routes.patch('/api/messages/{id}')
async def edit(request):
    mid=as_id(request.match_info['id']); c=db()
    try:
        r=msg(c,mid); x=access_message(c,r,request['user']['id']); not_archived(x)
        if r['deleted']: fail(409,'message deleted')
        if r['author_id']!=request['user']['id']: fail(403,'forbidden')
        b=parse_body(await request.read()); body=b.get('body')
        if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
        with tx(c):
            t=now(); c.execute('update messages set body=?,edited_at=? where id=?',(body,t,mid))
            c.execute('delete from mentions where message_id=?',(mid,))
            mids=__import__('core').resolve_mentions(c,body,r['author_id'],x['id'],x['workspace_id'])
            for muid in mids: c.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,muid))
            r=c.execute('select * from messages where id=?',(mid,)).fetchone(); emit(c,x['id'],'message.updated',{'message':message_obj(c,r)})
        return web.json_response({'message':message_obj(c,r)})
    finally:c.close()
@routes.delete('/api/messages/{id}')
async def delete(request):
    mid=as_id(request.match_info['id']); c=db()
    try:
        r=msg(c,mid); x=access_message(c,r,request['user']['id']); not_archived(x)
        owner=c.execute('select owner_id from workspaces where id=?',(x['workspace_id'],)).fetchone()['owner_id']
        if r['author_id']!=request['user']['id'] and owner!=request['user']['id']: fail(403,'forbidden')
        if not r['deleted']:
            with tx(c):
                c.execute('update messages set deleted=1 where id=?',(mid,))
                emit(c,x['id'],'message.deleted',{'message_id':mid,'parent_id':r['parent_id'],'message':{'id':mid,'channel_id':x['id'],'parent_id':r['parent_id']}})
        return web.json_response({'deleted':True})
    finally:c.close()
@routes.post('/api/messages/{id}/reactions')
async def add_reaction(request):
    mid=as_id(request.match_info['id']); c=db()
    try:
        r=msg(c,mid); x=access_message(c,r,request['user']['id']); not_archived(x)
        if r['deleted']: fail(404,'message not found')
        b=parse_body(await request.read()); emoji=b.get('emoji')
        if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
        exists=c.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(mid,request['user']['id'],emoji)).fetchone()
        if not exists:
            with tx(c):
                c.execute('insert into reactions values(?,?,?)',(mid,request['user']['id'],emoji))
                emit(c,x['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(c,mid)})
        return web.json_response({'reactions':reactions(c,mid)})
    finally:c.close()
@routes.delete('/api/messages/{id}/reactions/{emoji}')
async def remove_reaction(request):
    mid=as_id(request.match_info['id']); c=db()
    try:
        r=msg(c,mid); x=access_message(c,r,request['user']['id']); not_archived(x)
        if r['deleted']: fail(404,'message not found')
        emoji=request.match_info['emoji']; exists=c.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(mid,request['user']['id'],emoji)).fetchone()
        if exists:
            with tx(c):
                c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,request['user']['id'],emoji))
                emit(c,x['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(c,mid)})
        return web.json_response({'reactions':reactions(c,mid)})
    finally:c.close()

@routes.get('/api/search')
async def search(request):
    c=db()
    try:
        q=request.query.get('q','').strip()
        if not q: fail(400,'query required')
        n=lim(request.query); last=dec_cursor(request.query.get('cursor'),'search')
        wsid=request.query.get('workspace_id')
        if wsid is not None and as_id(wsid) is None: fail(400,'invalid workspace_id')
        rows=c.execute('select m.* from messages m join channels ch on ch.id=m.channel_id where m.deleted=0 and m.id<? and lower(m.body) like lower(?) escape "\\" order by m.id desc limit ?', (last or 9223372036854775807,'%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',n+1)).fetchall()
        rows=[r for r in rows if can_access(c,ch(c,r['channel_id']),request['user']['id']) and (wsid is None or ch(c,r['channel_id'])['workspace_id']==int(wsid))]
        more=len(rows)>n; rows=rows[:n]
        return web.json_response({'results':[message_obj(c,r) for r in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more else None})
    finally:c.close()
@routes.post('/api/messages/{id}/pin')
async def pin(request):
    c=db()
    try:
        r=msg(c,as_id(request.match_info['id'])); x=access_message(c,r,request['user']['id']); not_archived(x)
        if r['deleted']: fail(404,'message not found')
        old=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
        if old: return web.json_response({'pin':{'message_id':old['message_id'],'pinned_by':old['pinned_by'],'pinned_at':old['pinned_at']}})
        t=now()
        with tx(c): c.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],x['id'],request['user']['id'],t))
        return web.json_response({'pin':{'message_id':r['id'],'pinned_by':request['user']['id'],'pinned_at':t}})
    finally:c.close()
@routes.delete('/api/messages/{id}/pin')
async def unpin(request):
    c=db()
    try:
        r=msg(c,as_id(request.match_info['id'])); x=access_message(c,r,request['user']['id']); not_archived(x)
        if r['deleted']: fail(404,'message not found')
        with tx(c): c.execute('delete from pins where message_id=?',(r['id'],))
        return web.json_response({'unpinned':True})
    finally:c.close()
@routes.get('/api/channels/{id}/pins')
async def list_pins(request):
    c=db()
    try:
        x=ch(c,as_id(request.match_info['id'])); need_access(c,x,request['user']['id']); n=lim(request.query); last=dec_cursor(request.query.get('cursor'),'pins')
        rows=c.execute('select * from pins where channel_id=? and id<? order by id desc limit ?',(x['id'],last or 9223372036854775807,n+1)).fetchall()
        out=[]
        for r in rows[:n]:
            mr=c.execute('select * from messages where id=? and deleted=0',(r['message_id'],)).fetchone()
            if mr: out.append({'message':message_obj(c,mr),'message_id':r['message_id'],'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']})
        return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[n-1]['id']) if len(rows)>n else None})
    finally:c.close()

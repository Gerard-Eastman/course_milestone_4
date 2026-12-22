import sqlite3, json
from aiohttp import web
from core import *
routes=web.RouteTableDef()

def uid(req): return req['user']['id']
def lim(req):
    x=req.query.get('limit','50')
    if x=='': x='50'
    if not x.isdigit() or not 1<=int(x)<=200: raise ApiError(400,'invalid limit')
    return int(x)
def msgrow(mid):
    return db.execute('select * from messages where id=?',(mid,)).fetchone()
def live(mid):
    r=msgrow(mid)
    if not r or r['deleted']: raise ApiError(404,'message not found')
    return r


def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        rest=raw[1:]
        j=next((k for k,ch in enumerate(rest) if ch.isspace()),len(rest))
        cmd=rest[:j]
        text=rest[j:].strip()
        if cmd not in ('me','shrug','topic','invite','archive','unarchive'): raise ApiError(400,'unknown command')
        return cmd,text
    except ApiError: raise
    except Exception: return (None,None)

async def side_effect_command(c,wc,caller,cmd,text):
    w=db.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    if cmd=='me':
        if not text: raise ApiError(400,'text required')
        return None
    if cmd=='shrug':
        return None
    if cmd=='topic':
        if not is_ch_member(caller,c['id']) and w['owner_id']!=caller: raise ApiError(403,'forbidden')
        if len(text)>250: raise ApiError(400,'topic too long')
        with tx():
            db.execute('update channels set topic=? where id=?',(text,c['id']))
            emit(c['id'],'channel.updated',{'channel':channel_obj(get_channel(c['id']))})
        return web.json_response({'message':None,'channel':channel_obj(get_channel(c['id']))},status=201)
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): raise ApiError(400,'invalid invite')
        u=db.execute('select * from users where username=?',(text[1:],)).fetchone()
        if not u or not role_of(u['id'],c['workspace_id']): raise ApiError(400,'invalid invite')
        with tx():
            old=is_ch_member(u['id'],c['id'])
            db.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(c['id'],u['id'],now()))
            if not old: emit(c['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return web.json_response({'message':None,'channel':channel_obj(get_channel(c['id'])),'invited_user':user_obj(u)},status=201)
    if cmd in ('archive','unarchive'):
        if w['owner_id']!=caller: raise ApiError(403,'forbidden')
        val=cmd=='archive'
        if bool(c['is_archived'])!=val:
            with tx():
                db.execute('update channels set is_archived=? where id=?',(int(val),c['id']))
                emit(c['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(get_channel(c['id']))})
        return web.json_response({'message':None,'channel':channel_obj(get_channel(c['id']))},status=201)

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(request):
    c=get_channel(int(request.match_info['id']))
    # Authorization and archived precedence are evaluated before body validation.
    raw=await request.read()
    if c['is_archived']:
        try:
            probe=json.loads(raw) if raw else {}
            probe_text=probe.get('body') if isinstance(probe,dict) else None
        except Exception:
            probe_text=None
        if probe_text != '/unarchive':
            raise ApiError(423,'channel archived')
    else:
        need_access(uid(request),c['id'])
    try:
        b=json.loads(raw) if raw else {}
    except Exception:
        raise ApiError(400,'invalid JSON')
    if not isinstance(b,dict): raise ApiError(400,'body must be object')
    text=b.get('body')
    if not isinstance(text,str): raise ApiError(400,'invalid body')
    cmd,cmdtext=command_of(text)
    if cmd=='unarchive':
        w=db.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
        if w['owner_id']!=uid(request): raise ApiError(403,'forbidden')
    elif not c['is_archived']:
        pass
    if not text.strip() and cmd is None: raise ApiError(400,'invalid body')
    if cmd:
        if cmd in ('topic','invite','archive','unarchive'):
            return await side_effect_command(c,c,uid(request),cmd,cmdtext)
        if cmd=='me' and not cmdtext: raise ApiError(400,'text required')
        if cmd=='shrug': text=cmdtext+(' ' if cmdtext else '')+'¯\\_(ツ)_/¯'
        elif cmd=='me': pass
    parent=b.get('parent_id'); parent_id=None
    if parent is not None:
        parent_id=as_id(parent)
        if parent_id is None: raise ApiError(400,'invalid parent')
        p=live(parent_id)
        if p['channel_id']!=c['id']: raise ApiError(400,'parent channel mismatch')
    fids=b.get('file_ids')
    if fids is None: fids=[]
    if not isinstance(fids,list): raise ApiError(400,'invalid files')
    fids=[as_id(x) for x in fids]
    if any(x is None for x in fids): raise ApiError(400,'invalid files')
    if len(set(fids)) != len(fids): raise ApiError(400,'invalid files')
    for fid in fids:
        f=db.execute('select id from files where id=? and uploader_id=?',(fid,uid(request))).fetchone()
        attached=db.execute("select 1 from message_files where file_id=?",(fid,)).fetchone() if db.execute("select 1 from sqlite_master where type='table' and name='message_files'").fetchone() else None
        if not f or attached: raise ApiError(400,'invalid files')
    with tx():
        db.execute("create table if not exists message_files(message_id integer,file_id integer unique,pos integer not null default 0)")
        cur=db.execute('insert into messages(channel_id,author_id,body,parent_id,event_id,created_at,edited_at,deleted) values(?,?,?,?,?,?,?,0)',(c['id'],uid(request),text,parent_id,0,now(),None)); mid=cur.lastrowid
        for pos,fid in enumerate(fids): db.execute('insert into message_files(message_id,file_id,pos) values(?,?,?)',(mid,fid,pos))
        for mention in resolve_mentions(text,uid(request),c['workspace_id'],c['id']):
            db.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,mention))
        m=msgrow(mid)
        kind='message.reply' if parent_id is not None else 'message.created'
        eid,frame=emit(c['id'],kind,{'message':message_obj(m),**({'parent_id':parent_id} if parent_id is not None else {})})
        db.execute('update messages set event_id=? where id=?',(eid,mid))
        m=msgrow(mid)
    return web.json_response({'message':message_obj(m)},status=201)

@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(request):
    c=get_channel(int(request.match_info['id'])); need_access(uid(request),c['id'])
    n=lim(request); cur=dec_cursor(request.query.get('cursor'),'messages')
    q='select * from messages where channel_id=? and parent_id is null and deleted=0'
    args=[c['id']]
    if cur is not None: q+=' and id<?'; args.append(cur)
    rows=db.execute(q+' order by id desc limit ?',args+[n+1]).fetchall()
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'messages':[message_obj(x) for x in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})

@routes.get('/api/messages/{id:[0-9]+}/replies')
async def list_replies(request):
    p=live(int(request.match_info['id'])); need_access(uid(request),p['channel_id'])
    n=lim(request); cur=dec_cursor(request.query.get('cursor'),'replies')
    q='select * from messages where channel_id=? and parent_id=? and deleted=0'; args=[p['channel_id'],p['id']]
    if cur is not None: q+=' and id>?'; args.append(cur)
    rows=db.execute(q+' order by id asc limit ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    return web.json_response({'replies':[message_obj(x) for x in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})

@routes.patch('/api/messages/{id:[0-9]+}')
async def edit_message(request):
    r=msgrow(int(request.match_info['id']))
    if not r: raise ApiError(404,'message not found')
    not_archived(r['channel_id'])
    if r['author_id']!=uid(request): raise ApiError(403,'forbidden')
    if r['deleted']: raise ApiError(409,'message deleted')
    b=await body(request); text=b.get('body')
    if not isinstance(text,str) or not text.strip(): raise ApiError(400,'invalid body')
    with tx():
        t=now()
        db.execute('update messages set body=?,edited_at=? where id=?',(text,t,r['id']))
        db.execute('delete from mentions where message_id=?',(r['id'],))
        c=get_channel(r['channel_id'])
        for mention in resolve_mentions(text,uid(request),c['workspace_id'],c['id']):
            db.execute('insert into mentions(message_id,user_id) values(?,?)',(r['id'],mention))
        m=msgrow(r['id']); emit(r['channel_id'],'message.updated',{'message':message_obj(m)})
    return web.json_response({'message':message_obj(m)})

@routes.delete('/api/messages/{id:[0-9]+}')
async def delete_message(request):
    r=msgrow(int(request.match_info['id']))
    if not r: raise ApiError(404,'message not found')
    not_archived(r['channel_id'])
    w=db.execute('select * from workspaces where id=?',(get_channel(r['channel_id'])['workspace_id'],)).fetchone()
    if r['author_id']!=uid(request) and w['owner_id']!=uid(request): raise ApiError(403,'forbidden')
    if not r['deleted']:
        with tx():
            db.execute('update messages set deleted=1 where id=?',(r['id'],))
            emit(r['channel_id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return web.json_response({'deleted':True})

@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(request):
    r=live(int(request.match_info['id'])); not_archived(r['channel_id']); need_access(uid(request),r['channel_id'])
    b=await body(request); emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji: raise ApiError(400,'invalid emoji')
    with tx():
        old=db.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],uid(request),emoji)).fetchone()
        if not old:
            db.execute('insert into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],uid(request),emoji))
            emit(r['channel_id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':uid(request),'reactions':message_obj(r)['reactions']})
    return web.json_response({'reactions':message_obj(r)['reactions']})

@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(request):
    r=live(int(request.match_info['id'])); not_archived(r['channel_id']); need_access(uid(request),r['channel_id']); emoji=request.match_info['emoji']
    with tx():
        old=db.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],uid(request),emoji)).fetchone()
        if old:
            db.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],uid(request),emoji))
            emit(r['channel_id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':uid(request),'reactions':message_obj(r)['reactions']})
    return web.json_response({'reactions':message_obj(r)['reactions']})

@routes.get('/api/search')
async def search(request):
    q=request.query.get('q','').strip()
    if not q: raise ApiError(400,'query required')
    n=lim(request); cur=dec_cursor(request.query.get('cursor'),'search')
    wid=request.query.get('workspace_id')
    if wid is not None:
        wid=as_id(wid)
        if wid is None: raise ApiError(400,'invalid workspace_id')
        if not db.execute('select 1 from members where workspace_id=? and user_id=?',(wid,uid(request))).fetchone():
            return web.json_response({'results':[],'next_cursor':None})
    rows=db.execute('select m.* from messages m join channels c on c.id=m.channel_id where m.deleted=0 order by m.id desc').fetchall()
    rows=[x for x in rows if q.casefold() in x['body'].casefold() and (wid is None or get_channel(x['channel_id'])['workspace_id']==wid) and can_access(uid(request),x['channel_id'])]
    if cur is not None: rows=[x for x in rows if x['id']<cur]
    more=len(rows)>n; rows=rows[:n]
    return web.json_response({'results':[message_obj(x) for x in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more else None})

@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(request):
    r=live(int(request.match_info['id'])); not_archived(r['channel_id']); need_access(uid(request),r['channel_id'])
    old=db.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    if old: p=old
    else:
        with tx():
            db.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],r['channel_id'],uid(request),now()))
        p=db.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    return web.json_response({'pin':{'message_id':p['message_id'],'pinned_by':p['pinned_by'],'pinned_at':p['pinned_at']}})

@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(request):
    r=live(int(request.match_info['id'])); not_archived(r['channel_id']); need_access(uid(request),r['channel_id'])
    with tx(): db.execute('delete from pins where message_id=?',(r['id'],))
    return web.json_response({'unpinned':True})

@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(request):
    c=get_channel(int(request.match_info['id'])); need_access(uid(request),c['id'])
    n=lim(request); cur=dec_cursor(request.query.get('cursor'),'pins')
    q='select * from pins where channel_id=?'; args=[c['id']]
    if cur is not None: q+=' and id<?'; args.append(cur)
    rows=db.execute(q+' order by id desc limit ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for p in rows:
        m=msgrow(p['message_id'])
        if not m or m['deleted']: continue
        out.append({'message':message_obj(m),'pinned_by':p['pinned_by'],'pinned_at':p['pinned_at'],'message_id':p['message_id']})
    return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['id']) if more else None})

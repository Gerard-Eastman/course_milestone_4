from aiohttp import web
import re
from core import db,tx,fail,parse_body,now,as_id,get_channel,can_access,need_access,not_archived,message_obj,user_by_id,emit,enc_cursor,dec_cursor,role_of,resolve_mentions,channel_obj,user_obj,is_ch_member,scrub_events,resolve_mentions
def lim(req):
    x=req.query.get('limit')
    if x in (None,''): return 50
    if not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        rest=raw[1:]
        if not rest or rest[0].isspace(): return ('__invalid__',None)
        parts=rest.split(None,1); cmd=parts[0]; text=parts[1].strip() if len(parts)>1 else ''
        return (cmd,text)
    except Exception: return (None,None)
async def side_effect_command(c,ch,u,cmd,text):
    from api_channels import add_channel_member
    w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not is_ch_member(c,ch,u) and (not w or w['owner_id']!=u): fail(403,'forbidden')
        if len(text)>250: fail(400,'invalid topic')
        with tx(c):
            c.execute('update channels set topic=? where id=?',(text,ch['id']))
            r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(r)})
        r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        return {'message':None,'channel':channel_obj(r)}
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
        name=text[1:]; target=c.execute('select * from users where username=?',(name,)).fetchone()
        if not target or not w or not role_of(c,w['id'],target['id']): fail(400,'invalid invite')
        with tx(c): add_channel_member(c,ch,target['id'])
        r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        return {'message':None,'invited_user':user_obj(target),'channel':channel_obj(r)}
    if cmd in ('archive','unarchive'):
        if not w or w['owner_id']!=u: fail(403,'forbidden')
        value=cmd=='archive'; changed=bool(ch['is_archived'])!=value
        with tx(c):
            c.execute('update channels set is_archived=? where id=?',(int(value),ch['id']))
            r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
            if changed: emit(c,ch['id'],'channel.archived' if value else 'channel.unarchived',{'channel':channel_obj(r)})
        r=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        return {'message':None,'channel':channel_obj(r)}
    fail(400,'unknown command')
async def post_message(req):
    c=db(); ch=get_channel(c,int(req.match_info['id']))
    b=await parse_body(req); body=b.get('body')
    cmd,text=command_of(body)
    if ch['is_archived'] and cmd!='unarchive': fail(423,'channel is archived')
    need_access(c,ch,req['user']['id'])
    if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
    files=b.get('file_ids')
    if files is None: files=[]
    if not isinstance(files,list): fail(400,'invalid file')
    if files:
        ids=[]
        for x in files:
            fid=as_id(x)
            if fid is None or fid in ids: fail(400,'invalid file')
            ids.append(fid)
        marks=','.join('?' for _ in ids)
        rows=c.execute('select * from files where id in (%s)'%marks,ids).fetchall()
        if len(rows)!=len(ids) or any(x['uploader_id']!=req['user']['id'] or x['message_id'] is not None for x in rows): fail(400,'invalid file')
    parent=b.get('parent_id'); pid=None
    if parent is not None:
        pid=as_id(parent)
        if pid is None: fail(400,'invalid parent')
        pr=c.execute('select * from messages where id=?',(pid,)).fetchone()
        if not pr or pr['deleted']: fail(404,'parent not found')
        if pr['channel_id']!=ch['id']: fail(400,'parent channel mismatch')
    if cmd:
        if cmd=='me':
            if not text: fail(400,'invalid command')
        elif cmd=='shrug': body=text+(' ' if text else '')+'¯\\_(ツ)_/¯'
        elif cmd not in ('topic','invite','archive','unarchive'): fail(400,'unknown command')
        if cmd in ('topic','invite','archive','unarchive'):
            out=await side_effect_command(c,ch,req['user']['id'],cmd,text); c.close()
            return web.json_response(out,status=201)
    with tx(c):
        cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(ch['id'],req['user']['id'],body,pid,now())); mid=cur.lastrowid
        for mention in resolve_mentions(c,body,ch['id'],req['user']['id']): c.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,mention))
        for pos,fid in enumerate(files): c.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fid))
        r=c.execute('select * from messages where id=?',(mid,)).fetchone(); kind='message.reply' if pid is not None else 'message.created'; fields={'message':message_obj(c,r)}
        if pid is not None: fields['parent_id']=pid
        eid,_=emit(c,ch['id'],kind,fields); c.execute('update messages set event_id=? where id=?',(eid,mid))
    out=message_obj(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); c.close(); return web.json_response({'message':out},status=201)
async def list_messages(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id']); n=lim(req); cur=dec_cursor(req.query.get('cursor'),'messages')
    q='select * from messages where channel_id=? and parent_id is null and deleted=0'
    args=[ch['id']]
    if cur is not None:q+=' and id<?';args.append(cur)
    rows=c.execute(q+' order by id desc limit ?',args+[n+1]).fetchall(); extra=len(rows)>n; rows=rows[:n]
    out={'messages':[message_obj(c,r) for r in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if extra and rows else None}; c.close(); return web.json_response(out)
async def list_replies(req):
    c=db(); parent=get_channel(c,int(req.match_info['id'])) if False else None
    mid=as_id(req.match_info['id'])
    p=c.execute('select * from messages where id=?',(mid,)).fetchone()
    if not p: fail(404,'message not found')
    ch=get_channel(c,p['channel_id']); need_access(c,ch,req['user']['id'])
    if p['deleted']: fail(404,'message not found')
    n=lim(req); cur=dec_cursor(req.query.get('cursor'),'replies'); args=[mid]; q='select * from messages where parent_id=? and deleted=0'
    if cur is not None:q+=' and id>?';args.append(cur)
    rows=c.execute(q+' order by id asc limit ?',args+[n+1]).fetchall(); extra=len(rows)>n; rows=rows[:n]
    out={'replies':[message_obj(c,r) for r in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if extra and rows else None}; c.close(); return web.json_response(out)
async def edit_message(req):
    c=db(); r=c.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'message not found')
    ch=get_channel(c,r['channel_id'])
    if ch['is_archived']: fail(423,'channel is archived')
    need_access(c,ch,req['user']['id'])
    if r['deleted']: fail(409,'message deleted')
    if r['author_id']!=req['user']['id']: fail(403,'forbidden')
    b=await parse_body(req); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
    with tx(c):
        edited=now(); c.execute('update messages set body=?,edited_at=? where id=?',(body,edited,r['id']))
        c.execute('delete from mentions where message_id=?',(r['id'],))
        for mention in resolve_mentions(c,body,ch['id'],req['user']['id']):
            c.execute('insert into mentions(message_id,user_id) values(?,?)',(r['id'],mention))
        x=c.execute('select * from messages where id=?',(r['id'],)).fetchone(); emit(c,ch['id'],'message.updated',{'message':message_obj(c,x)})
    x=c.execute('select * from messages where id=?',(r['id'],)).fetchone(); out=message_obj(c,x); c.close(); return web.json_response({'message':out})
async def delete_message(req):
    c=db(); r=c.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'message not found')
    ch=get_channel(c,r['channel_id'])
    if ch['is_archived']: fail(423,'channel is archived')
    need_access(c,ch,req['user']['id']); owner=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()['owner_id']
    if r['author_id']!=req['user']['id'] and owner!=req['user']['id']: fail(403,'forbidden')
    if not r['deleted']:
        with tx(c):
            c.execute('update messages set deleted=1,body=? where id=?',('',r['id']))
            scrub_events(c,r)
            emit(c,ch['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    c.close(); return web.json_response({'deleted':True})
async def add_reaction(req):
    return await reaction(req,True)
async def remove_reaction(req):
    return await reaction(req,False)
async def reaction(req,adding):
    c=db(); r=c.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(c,r['channel_id'])
    if ch['is_archived']: fail(423,'channel is archived')
    need_access(c,ch,req['user']['id']); emoji=req.match_info.get('emoji')
    if adding:
        b=await parse_body(req); emoji=b.get('emoji')
        if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
    old=c.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],emoji)).fetchone()
    if adding and not old:
        with tx(c):
            c.execute('insert into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],req['user']['id'],emoji))
            x=c.execute('select * from messages where id=?',(r['id'],)).fetchone(); emit(c,ch['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':message_obj(c,x)['reactions']})
    elif not adding and old:
        with tx(c):
            c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],emoji))
            x=c.execute('select * from messages where id=?',(r['id'],)).fetchone(); emit(c,ch['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':req['user']['id'],'reactions':message_obj(c,x)['reactions']})
    x=c.execute('select * from messages where id=?',(r['id'],)).fetchone(); out=message_obj(c,x)['reactions']; c.close(); return web.json_response({'reactions':out})
async def search(req):
    c=db(); q=req.query.get('q','').strip()
    if not q: fail(400,'invalid query')
    wid=req.query.get('workspace_id')
    if wid is not None and as_id(wid) is None: fail(400,'invalid workspace_id')
    if wid is not None:
        w=c.execute('select id from workspaces where id=?',(as_id(wid),)).fetchone()
        if not w or not role_of(c,w['id'],req['user']['id']):
            c.close(); return web.json_response({'results':[],'next_cursor':None})
    n=lim(req); cur=dec_cursor(req.query.get('cursor'),'search')
    rows=c.execute('select m.* from messages m where m.deleted=0 order by m.id desc').fetchall()
    rows=[r for r in rows if q.casefold() in r['body'].casefold() and (wid is None or c.execute('select workspace_id from channels where id=?',(r['channel_id'],)).fetchone()['workspace_id']==as_id(wid)) and can_access(c,c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone(),req['user']['id'])]
    if cur is not None: rows=[r for r in rows if r['id']<cur]
    extra=len(rows)>n; rows=rows[:n]
    out={'results':[message_obj(c,r) for r in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if extra and rows else None}
    c.close(); return web.json_response(out)
async def pin(req):
    c=db(); r=c.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(c,r['channel_id'])
    if ch['is_archived']: fail(423,'channel is archived')
    need_access(c,ch,req['user']['id'])
    x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    if not x:
        with tx(c): c.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],ch['id'],req['user']['id'],now()))
        x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    out={'message_id':int(x['message_id']),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at']}
    c.close(); return web.json_response({'pin':out})
async def unpin(req):
    c=db(); r=c.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(c,r['channel_id'])
    if ch['is_archived']: fail(423,'channel is archived')
    need_access(c,ch,req['user']['id'])
    with tx(c): c.execute('delete from pins where message_id=?',(r['id'],))
    c.close(); return web.json_response({'unpinned':True})
async def list_pins(req):
    c=db(); ch=get_channel(c,int(req.match_info['id'])); need_access(c,ch,req['user']['id'])
    n=lim(req); cur=dec_cursor(req.query.get('cursor'),'pins'); args=[ch['id']]; q='select * from pins where channel_id=?'
    if cur is not None: q+=' and id<?'; args.append(cur)
    rows=c.execute(q+' order by id desc limit ?',args+[n+1]).fetchall()
    extra=len(rows)>n; rows=rows[:n]; out=[]
    for p in rows:
        m=c.execute('select * from messages where id=? and deleted=0',(p['message_id'],)).fetchone()
        if m: out.append({'message':message_obj(c,m),'pinned_by':int(p['pinned_by']),'pinned_at':p['pinned_at'],'message_id':int(p['message_id'])})
    outcur=enc_cursor('pins',rows[-1]['id']) if extra and rows else None
    c.close(); return web.json_response({'pins':out,'next_cursor':outcur})

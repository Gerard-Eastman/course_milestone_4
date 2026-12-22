from aiohttp import web
import json
from core import db,tx,fail,parse_body,now,as_id,get_channel,can_access,need_access,not_archived,message_obj,message_obj_conn,enc_cursor,dec_cursor,emit,role_of,file_obj,is_ch_member,user_obj,channel_obj,scrub_events
routes=web.RouteTableDef()
def limit(q):
 x=q.get('limit','50')
 if x=='': x='50'
 if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
 return int(x)
def msg(cid,mid):
 c=db(); r=c.execute('select * from messages where id=? and channel_id=?',(mid,cid)).fetchone(); c.close()
 if not r or r['deleted']: fail(404,'message not found')
 return r
@routes.post('/api/channels/{id}/messages')
async def post(request):
 cid=as_id(request.match_info['id']); ch=get_channel(cid); uid=request['user']['id']; b=parse_body(request); body=b.get('body'); command,text=command_of(body) if isinstance(body,str) else (None,None)
 if command is not None and command not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
 if command!='unarchive': not_archived(ch)
 need_access(uid,ch)
 if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
 if command=='me' and not text: fail(400,'missing text')
 if command=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
 if command in ('topic','invite','archive','unarchive'):
  with tx() as c: result=side_effect_command(c,ch,uid,command,text)
  return web.json_response(result,status=201)
 parent=b.get('parent_id'); pid=None
 file_ids=b.get('file_ids')
 if file_ids is not None and file_ids != []:
  if not isinstance(file_ids,list): fail(400,'invalid files')
  c=db()
  for fid in file_ids:
   if as_id(fid) is None or not c.execute('select 1 from files where id=? and uploader_id=?',(as_id(fid),uid)).fetchone(): c.close(); fail(400,'invalid file')
  c.close()
 if parent is not None:
  pid=as_id(parent)
  if pid is None: fail(400,'invalid parent')
  c=db(); pr=c.execute('select * from messages where id=?',(pid,)).fetchone(); c.close()
  if not pr or pr['deleted']: fail(404,'parent not found')
  if pr['channel_id']!=cid: fail(400,'wrong channel')
 file_ids=b.get('file_ids')
 if file_ids is None: file_ids=[]
 if not isinstance(file_ids,list): fail(400,'invalid files')
 fids=[]
 for x in file_ids:
  fid=as_id(x)
  if fid is None or fid in fids: fail(400,'invalid file')
  fids.append(fid)
 if fids:
  c0=db()
  for fid in fids:
   if not c0.execute('select 1 from files where id=? and uploader_id=? and message_id is null',(fid,uid)).fetchone(): c0.close(); fail(400,'invalid file')
  c0.close()
 mention_ids=resolve_mentions(uid,cid,body)
 with tx() as c:
  t=now(); c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(cid,uid,body,pid,t))
  mid=c.execute('select last_insert_rowid() id').fetchone()['id']
  for pos,fid in enumerate(fids): c.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fid))
  for midx in mention_ids: c.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,midx))
  r=c.execute('select * from messages where id=?',(mid,)).fetchone(); mo=message_obj(r); mo['files']=[file_obj(x) for x in c.execute('select * from files where message_id=? order by pos',(mid,)).fetchall()]; kind='message.reply' if pid is not None else 'message.created'; eid,frame=emit(c,cid,kind,{'message':mo,**({'parent_id':pid} if pid is not None else {})}); c.execute('update messages set event_id=? where id=?',(eid,mid))
 mo=message_obj(r)
 return web.json_response({'message':mo},status=201)
@routes.get('/api/channels/{id}/messages')
async def history(request):
 cid=as_id(request.match_info['id']); ch=get_channel(cid); need_access(request['user']['id'],ch); n=limit(request.query); cur=dec_cursor(request.query.get('cursor'),'messages') if request.query.get('cursor') else None
 c=db(); q='select * from messages where channel_id=? and parent_id is null and deleted=0'; args=[cid]
 if cur is not None:q+=' and id<?';args.append(cur)
 q+=' order by id desc limit ?';args.append(n+1); rows=c.execute(q,args).fetchall(); c.close()
 more=len(rows)>n; rows=rows[:n]
 return web.json_response({'messages':[message_obj(x) for x in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})
@routes.get('/api/messages/{id}/replies')
async def replies(request):
 mid=as_id(request.match_info['id']); c=db(); parent=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.close()
 if not parent or parent['deleted']: fail(404,'message not found')
 ch=get_channel(parent['channel_id']); need_access(request['user']['id'],ch); n=limit(request.query); cur=dec_cursor(request.query.get('cursor'),'replies') if request.query.get('cursor') else None
 c=db(); q='select * from messages where parent_id=? and deleted=0'; args=[mid]
 if cur is not None:q+=' and id>?';args.append(cur)
 q+=' order by id asc limit ?';args.append(n+1); rows=c.execute(q,args).fetchall(); c.close(); more=len(rows)>n; rows=rows[:n]
 return web.json_response({'replies':[message_obj(x) for x in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})
@routes.patch('/api/messages/{id}')
async def edit(request):
 mid=as_id(request.match_info['id']); c=db(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.close()
 if not r: fail(404,'message not found')
 ch=get_channel(r['channel_id']); not_archived(ch)
 if r['author_id']!=request['user']['id']: fail(403,'forbidden')
 if r['deleted']: fail(409,'deleted')
 b=parse_body(request); body=b.get('body')
 if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
 mention_ids=resolve_mentions(request['user']['id'],ch['id'],body)
 with tx() as c:
  c.execute('update messages set body=?,edited_at=? where id=?',(body,now(),mid)); c.execute('delete from mentions where message_id=?',(mid,))
  for midx in mention_ids: c.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,midx))
  r=c.execute('select * from messages where id=?',(mid,)).fetchone(); mo=message_obj_conn(c,r); eid,frame=emit(c,ch['id'],'message.updated',{'message':mo}); c.execute('update messages set event_id=? where id=?',(eid,mid))
 c2=db(); er=c2.execute('select payload from events where channel_id=? and event_id=?',(ch['id'],eid)).fetchone(); mo=json.loads(er['payload'])['message']; c2.close()
 return web.json_response({'message':mo})
@routes.delete('/api/messages/{id}')
async def delete(request):
 mid=as_id(request.match_info['id']); c=db(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.close()
 if not r: fail(404,'message not found')
 ch=get_channel(r['channel_id']); not_archived(ch); uid=request['user']['id']
 if r['author_id']!=uid and role_of(uid,ch['workspace_id'])!='owner': fail(403,'forbidden')
 if not r['deleted']:
  with tx() as c:
   c.execute('update messages set deleted=1,body=? where id=?',('',mid)); scrub_events(c,r); emit(c,ch['id'],'message.deleted',{'message_id':mid,'parent_id':r['parent_id'],'message':{'id':mid,'channel_id':ch['id'],'parent_id':r['parent_id']}})
 return web.json_response({'deleted':True})
@routes.post('/api/messages/{id}/reactions')
async def react(request):
 mid=as_id(request.match_info['id']); c=db(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.close()
 if not r or r['deleted']: fail(404,'message not found')
 ch=get_channel(r['channel_id']); need_access(request['user']['id'],ch); not_archived(ch); b=parse_body(request); emoji=b.get('emoji')
 if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
 with tx() as c:
  c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(mid,request['user']['id'],emoji)); changed=c.execute('select changes()').fetchone()[0]; rr=c.execute('select * from messages where id=?',(mid,)).fetchone()
  rx=[]
  for z in c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(mid,)).fetchall():
   g=next((q for q in rx if q['emoji']==z['emoji']),None)
   if not g: g={'emoji':z['emoji'],'count':0,'user_ids':[]}; rx.append(g)
   g['count']+=1; g['user_ids'].append(z['user_id'])
  if changed: emit(c,ch['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':request['user']['id'],'reactions':rx})
 return web.json_response({'reactions':message_obj(rr)['reactions']})
@routes.delete('/api/messages/{id}/reactions/{emoji}')
async def unreact(request):
 mid=as_id(request.match_info['id']); c=db(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.close()
 if not r or r['deleted']: fail(404,'message not found')
 ch=get_channel(r['channel_id']); need_access(request['user']['id'],ch); not_archived(ch)
 with tx() as c:
  c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,request['user']['id'],request.match_info['emoji'])); changed=c.execute('select changes()').fetchone()[0]; rr=c.execute('select * from messages where id=?',(mid,)).fetchone()
  rx=[]
  for z in c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(mid,)).fetchall():
   g=next((q for q in rx if q['emoji']==z['emoji']),None)
   if not g: g={'emoji':z['emoji'],'count':0,'user_ids':[]}; rx.append(g)
   g['count']+=1; g['user_ids'].append(z['user_id'])
  if changed: emit(c,ch['id'],'reaction.removed',{'message_id':mid,'emoji':request.match_info['emoji'],'user_id':request['user']['id'],'reactions':rx})
 return web.json_response({'reactions':message_obj(rr)['reactions']})

import re
def resolve_mentions(uid,cid,body):
    c=db()
    ch=c.execute('select workspace_id from channels where id=?',(cid,)).fetchone()
    if not ch:
        c.close()
        return []
    cm=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,)).fetchall()]
    members={x['user_id'] for x in c.execute('select user_id from members where workspace_id=?',(ch['workspace_id'],)).fetchall()}
    users={}
    if members:
        marks=','.join('?'*len(members))
        users={x['username']:x['id'] for x in c.execute('select id,username from users where id in ('+marks+')',tuple(members)).fetchall()}
    groups={}
    for g in c.execute('select id,handle from groups where workspace_id=? order by id',(ch['workspace_id'],)).fetchall():
        groups[g['handle']]=[x['user_id'] for x in c.execute('select user_id from group_members where group_id=? order by rowid',(g['id'],)).fetchall()]
    out=[]
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        tok=m.group(1)
        if tok in groups:
            ids=[x for x in groups[tok] if x in cm]
        elif tok.split('-',1)[0]=='channel':
            ids=cm
        elif tok.split('-',1)[0]=='here':
            ids=[x for x in cm if c.execute('select 1 from presence where user_id=?',(x,)).fetchone()]
        else:
            name=tok.split('-',1)[0]
            ids=[users[name]] if name in users else []
        for x in ids:
            if x!=uid and x not in out:
                out.append(x)
    c.close()
    return out

@routes.get('/api/search')
async def search(request):
    q=request.query.get('q','').strip()
    if not q: fail(400,'invalid query')
    n=limit(request.query); cur=dec_cursor(request.query.get('cursor'),'search') if request.query.get('cursor') else None
    wid=request.query.get('workspace_id')
    if wid is not None and as_id(wid) is None: fail(400,'invalid workspace')
    c=db(); rows=c.execute('select m.* from messages m join channels ch on ch.id=m.channel_id where m.deleted=0 and lower(m.body) like lower(?) escape "\\" order by m.id desc',('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',)).fetchall()
    out=[]
    for r in rows:
        if cur is not None and r['id']>=cur: continue
        if wid is not None and r['workspace_id'] if False else False: pass
        ch=c.execute('select * from channels where id=?',(r['channel_id'],)).fetchone()
        if wid is not None and ch['workspace_id']!=int(wid): continue
        if can_access(request['user']['id'],ch): out.append(r)
    c.close(); more=len(out)>n; out=out[:n]
    return web.json_response({'results':[message_obj(x) for x in out],'next_cursor':enc_cursor('search',out[-1]['id']) if more else None})

@routes.post('/api/messages/{id}/pin')
async def pin(request):
    mid=as_id(request.match_info['id']); c=db(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.close()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(r['channel_id']); need_access(request['user']['id'],ch); not_archived(ch)
    with tx() as c:
        p=c.execute('select * from pins where message_id=?',(mid,)).fetchone()
        if not p:
            c.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(mid,ch['id'],request['user']['id'],now()))
            p=c.execute('select * from pins where message_id=?',(mid,)).fetchone()
    return web.json_response({'pin':{'message_id':p['message_id'],'pinned_by':p['pinned_by'],'pinned_at':p['pinned_at']}})

@routes.delete('/api/messages/{id}/pin')
async def unpin(request):
    mid=as_id(request.match_info['id']); c=db(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); c.close()
    if not r or r['deleted']: fail(404,'message not found')
    ch=get_channel(r['channel_id']); need_access(request['user']['id'],ch); not_archived(ch)
    with tx() as c: c.execute('delete from pins where message_id=?',(mid,))
    return web.json_response({'unpinned':True})

@routes.get('/api/channels/{id}/pins')
async def list_pins(request):
    cid=as_id(request.match_info['id']); ch=get_channel(cid); need_access(request['user']['id'],ch); n=limit(request.query); cur=dec_cursor(request.query.get('cursor'),'pins') if request.query.get('cursor') else None
    c=db(); q='select * from pins where channel_id=?'; args=[cid]
    if cur is not None:q+=' and id<?';args.append(cur)
    q+=' and message_id in (select id from messages where deleted=0) order by id desc limit ?';args.append(n+1); rows=c.execute(q,args).fetchall(); c.close(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for p in rows:
        mr=msg(cid,p['message_id']); out.append({'message':message_obj(mr),'pinned_by':p['pinned_by'],'pinned_at':p['pinned_at'],'message_id':p['message_id']})
    return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['id']) if more else None})

def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        m=re.match(r'^/([^\s]*)(?:\s+(.*))?$',raw,flags=re.S)
        if not m:return (None,None)
        return m.group(1), (m.group(2) or '').strip()
    except Exception:return (None,None)

def side_effect_command(c,ch,uid,command,text):
    owner=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
    owner_id=owner['owner_id'] if owner else None
    if command=='topic':
        if not (is_ch_member(uid,ch['id']) or uid==owner_id): fail(403,'forbidden')
        if len(text)>250: fail(400,'invalid topic')
        c.execute('update channels set topic=? where id=?',(text,ch['id'])); out=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        emit(c,ch['id'],'channel.updated',{'channel':channel_obj(out)})
        return {'message':None,'channel':channel_obj(out)}
    if command=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
        u=c.execute('select * from users where username=?',(text[1:],)).fetchone()
        mem=c.execute('select 1 from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'] if u else -1)).fetchone() if u else None
        if not u or not mem: fail(400,'invalid invite')
        before=c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone()
        c.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(ch['id'],u['id'],now()))
        if not before: emit(c,ch['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        out=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        return {'message':None,'channel':channel_obj(out),'invited_user':user_obj(u)}
    if command in ('archive','unarchive'):
        if uid!=owner_id: fail(403,'forbidden')
        val=command=='archive'; old=bool(ch['is_archived'])
        c.execute('update channels set is_archived=? where id=?',(int(val),ch['id'])); out=c.execute('select * from channels where id=?',(ch['id'],)).fetchone()
        if old!=val: emit(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(out)})
        return {'message':None,'channel':channel_obj(out)}
    return None

from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,can_access,emit,message_obj,user_by_id,channel_obj,role_of,user_obj
import json
routes=web.RouteTableDef()
def msg(c,i):
 r=c.execute('SELECT * FROM messages WHERE id=?',(i,)).fetchone()
 if not r: fail(404,'message not found')
 return r
def alive(c,i):
 r=msg(c,i)
 if r['deleted']: fail(404,'message not found')
 return r
def reactions(c,mid):
 out=[]
 for r in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall():
  x=next((z for z in out if z['emoji']==r['emoji']),None)
  if not x: x={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(x)
  x['count']+=1; x['user_ids'].append(int(r['user_id']))
 return out
def mobj(c,r):
 x=message_obj(c,r); x['reactions']=reactions(c,r['id']); return x
def limit_cur(q,kind):
 raw=q.get('limit','50')
 if raw=='': raw='50'
 if not raw.isdigit() or not 1<=int(raw)<=200: fail(400,'invalid limit')
 lim=int(raw); cur=q.get('cursor')
 last=None
 if cur:
  import base64
  try:
   z=json.loads(base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)))
   if not isinstance(z,list) or len(z)!=2 or z[0]!=kind or not isinstance(z[1],int) or z[1]<=0: raise ValueError()
   last=z[1]
  except: fail(400,'invalid cursor')
 return lim,last

def command_of(body):
    if not isinstance(body,str) or not body.startswith('/') or body.startswith('//'):
        return (None,None)
    rest=body[1:]
    if not rest or rest[0].isspace():
        return ('', '')
    i=0
    while i<len(rest) and not rest[i].isspace():
        i+=1
    return rest[:i], rest[i:].strip()
def slash_result(c,ch,u,cmd,text):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone() and (not w or w['owner_id']!=u): fail(403,'forbidden')
        if len(text)>250: fail(400,'invalid topic')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
            emit(c,ch['id'],'channel.updated',{'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
        return {'message':None,'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())}
    if cmd in ('archive','unarchive'):
        if not w or w['owner_id']!=u: fail(403,'forbidden')
        val=cmd=='archive'
        if bool(ch['is_archived'])!=val:
            with tx(c):
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(val),ch['id']))
                emit(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
        return {'message':None,'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())}
    if cmd=='invite':
        if not text.startswith('@') or len(text)<2: fail(400,'invalid invite')
        urow=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not urow or not role_of(c,ch['workspace_id'],urow['id']): fail(400,'invalid invite')
        if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],urow['id'])).fetchone():
            with tx(c):
                c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],urow['id'],now()))
                emit(c,ch['id'],'member.joined',{'user_id':urow['id'],'user':user_obj(urow)})
        return {'message':None,'invited_user':user_obj(urow),'channel':channel_obj(ch)}
    return None
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post(request):
 b=await parse_body(request); cid=int(request.match_info['id']); c=db()
 try:
  raw=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
  if not raw: fail(404,'channel not found')
  body=b.get('body')
  cmd,text=command_of(body)
  if cmd not in (None,'me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
  if raw['is_archived'] and cmd!='unarchive': fail(423,'channel archived')
  if cmd=='unarchive':
   result=slash_result(c,raw,request['user']['id'],cmd,text); return web.json_response(result,status=201)
  ch=can_access(c,request['user']['id'],cid,True)
  if cmd in ('topic','invite','archive'):
   result=slash_result(c,ch,request['user']['id'],cmd,text); return web.json_response(result,status=201)
  if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
  if cmd=='me' and not text: fail(400,'invalid command')
  if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
  files=b.get('file_ids')
  if files is None: files=[]
  if not isinstance(files,list): fail(400,'invalid file')
  fids=[]
  for z in files:
   zi=as_id(z)
   if zi is None or zi in fids: fail(400,'invalid file')
   fids.append(zi)
  if fids:
   qs=','.join('?'*len(fids))
   fr=c.execute('SELECT * FROM files WHERE id IN ('+qs+') AND uploader_id=? AND message_id IS NULL',tuple(fids+[request['user']['id']])).fetchall()
   if len(fr)!=len(fids): fail(400,'invalid file')
  pid=b.get('parent_id')
  if pid is not None:
   pid=as_id(pid)
   if pid is None: fail(400,'invalid parent')
   p=alive(c,pid)
   if p['channel_id']!=cid: fail(400,'parent channel mismatch')
  with tx(c):
   mid=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(cid,request['user']['id'],body,pid,now())).lastrowid
   r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   save_mentions(c,mid,resolve_for(c,cid,request['user']['id'],body))
   for pos,fid in enumerate(fids): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,fid))
   r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   mo=mobj(c,r); kind='message.reply' if pid is not None else 'message.created'
   eid=emit(c,cid,kind,{'message':mo,**({'parent_id':pid} if pid is not None else {})})
   c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
  return web.json_response({'message':mobj(c,r)},status=201)
 finally:c.close()
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def listing(request):
 c=db()
 try:
  cid=int(request.match_info['id']); can_access(c,request['user']['id'],cid)
  lim,last=limit_cur(request.query,'messages')
  q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
  args=[cid]
  if last is not None:q+=' AND id<?';args.append(last)
  q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1)
  rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
  nxt=None
  if more:
   import base64
   nxt=base64.urlsafe_b64encode(json.dumps(['messages',rows[-1]['id']]).encode()).decode().rstrip('=')
  return web.json_response({'messages':[mobj(c,r) for r in rows],'next_cursor':nxt})
 finally:c.close()
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(request):
 c=db()
 try:
  parent=alive(c,int(request.match_info['id'])); can_access(c,request['user']['id'],parent['channel_id'])
  lim,last=limit_cur(request.query,'replies'); q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[parent['id']]
  if last is not None:q+=' AND id>?';args.append(last)
  q+=' ORDER BY id ASC LIMIT ?';args.append(lim+1); rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
  nxt=None
  if more:
   import base64
   nxt=base64.urlsafe_b64encode(json.dumps(['replies',rows[-1]['id']]).encode()).decode().rstrip('=')
  return web.json_response({'replies':[mobj(c,r) for r in rows],'next_cursor':nxt})
 finally:c.close()
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(request):
 b=await parse_body(request); c=db()
 try:
  r=msg(c,int(request.match_info['id'])); can_access(c,request['user']['id'],r['channel_id'],True)
  if r['deleted']: fail(409,'deleted message')
  if r['author_id']!=request['user']['id']: fail(403,'forbidden')
  body=b.get('body')
  if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
  with tx(c):
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,now(),r['id']))
   save_mentions(c,r['id'],resolve_for(c,r['channel_id'],request['user']['id'],body))
   nr=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()
   emit(c,r['channel_id'],'message.updated',{'message':mobj(c,nr)})
  return web.json_response({'message':mobj(c,nr)})
 finally:c.close()
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(request):
 c=db()
 try:
  r=msg(c,int(request.match_info['id'])); can_access(c,request['user']['id'],r['channel_id'],True)
  w=c.execute('SELECT * FROM workspaces WHERE id=(SELECT workspace_id FROM channels WHERE id=?)',(r['channel_id'],)).fetchone()
  if r['author_id']!=request['user']['id'] and w['owner_id']!=request['user']['id']: fail(403,'forbidden')
  if not r['deleted']:
   with tx(c):
    c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
    from core import scrub_events
    scrub_events(c,r)
    emit(c,r['channel_id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
  return web.json_response({'deleted':True})
 finally:c.close()
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(request):
 b=await parse_body(request); emoji=b.get('emoji'); c=db()
 try:
  r=alive(c,int(request.match_info['id'])); can_access(c,request['user']['id'],r['channel_id'],True)
  if not isinstance(emoji,str) or not emoji: fail(400,'invalid emoji')
  old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji)).fetchone()
  if not old:
   with tx(c):
    c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],request['user']['id'],emoji))
    emit(c,r['channel_id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(c,r['id'])})
  return web.json_response({'reactions':reactions(c,r['id'])})
 finally:c.close()
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(request):
 c=db()
 try:
  r=alive(c,int(request.match_info['id'])); can_access(c,request['user']['id'],r['channel_id'],True); emoji=request.match_info['emoji']
  old=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji)).fetchone()
  if old:
   with tx(c):
    c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji))
    emit(c,r['channel_id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(c,r['id'])})
  return web.json_response({'reactions':reactions(c,r['id'])})
 finally:c.close()
import re, time
def resolve_for(c,ch,author,body):
    row=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
    if not row: return []
    wid=row['workspace_id']; ids=[]
    for tok in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        vals=[]
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(wid,tok)).fetchone()
        if g: vals=[x['user_id'] for x in c.execute('SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=? ORDER BY gm.rowid',(g['id'],ch)).fetchall()]
        elif tok.split('-')[0] in ('channel','here'):
            if tok.split('-')[0]=='channel': vals=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(ch,)).fetchall()]
            else: vals=[x['user_id'] for x in c.execute('SELECT cm.user_id FROM channel_members cm WHERE cm.channel_id=? AND EXISTS (SELECT 1 FROM presence p WHERE p.user_id=cm.user_id) ORDER BY cm.rowid',(ch,)).fetchall()]
        else:
            u=c.execute('SELECT id FROM users WHERE username=?',(tok.split('-')[0],)).fetchone()
            if u and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,u['id'])).fetchone(): vals=[u['id']]
        for i in vals:
            if int(i)!=int(author) and int(i) not in ids: ids.append(int(i))
    return ids
def save_mentions(c,mid,ids):
    c.execute('DELETE FROM mentions WHERE message_id=?',(mid,))
    for uid in ids: c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,uid))
@routes.get('/api/search')
async def search(request):
    q=request.query.get('q','').strip()
    if not q: fail(400,'invalid query')
    c=db()
    try:
        lim,last=limit_cur(request.query,'search'); wid=request.query.get('workspace_id')
        if wid is not None:
            wid=as_id(wid)
            if wid is None: fail(400,'invalid workspace_id')
            if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,request['user']['id'])).fetchone():
                return web.json_response({'results':[],'next_cursor':None})
        rows=c.execute('SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE ? AND (? IS NULL OR ch.workspace_id=?) AND m.id<? ORDER BY m.id DESC LIMIT ?',('%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%','\\',wid,wid,last or 9223372036854775807,lim+1)).fetchall()
        rows=[r for r in rows if (wid is None or r['channel_id'] is not None) and _accessible(c,request['user']['id'],r['channel_id'])]
        more=len(rows)>lim; rows=rows[:lim]; nxt=cursor('search',rows[-1]['id']) if more else None
        return web.json_response({'results':[mobj(c,r) for r in rows],'next_cursor':nxt})
    finally:c.close()
def _accessible(c,u,ch):
    try: can_access(c,u,ch); return True
    except Exception: return False
def cursor(k,i):
 import base64
 return base64.urlsafe_b64encode(json.dumps([k,int(i)]).encode()).decode().rstrip('=')
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(request):
 c=db()
 try:
  r=alive(c,int(request.match_info['id'])); can_access(c,request['user']['id'],r['channel_id'],True)
  x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
  if not x:
   with tx(c):
    c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],r['channel_id'],request['user']['id'],now()))
    x=c.execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
  return web.json_response({'pin':{'message_id':int(x['message_id']),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at']}})
 finally:c.close()
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(request):
 c=db()
 try:
  r=alive(c,int(request.match_info['id'])); can_access(c,request['user']['id'],r['channel_id'],True)
  with tx(c): c.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
  return web.json_response({'unpinned':True})
 finally:c.close()
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(request):
 c=db()
 try:
  ch=int(request.match_info['id']); can_access(c,request['user']['id'],ch)
  lim,last=limit_cur(request.query,'pins')
  q='SELECT p.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'; args=[ch]
  if last is not None:q+=' AND p.id<?';args.append(last)
  q+=' ORDER BY p.id DESC LIMIT ?';args.append(lim+1)
  rows=c.execute(q,args).fetchall(); more=len(rows)>lim; rows=rows[:lim]
  out=[]
  for x in rows:
   mr=c.execute('SELECT * FROM messages WHERE id=?',(x['message_id'],)).fetchone()
   out.append({'message':mobj(c,mr),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at'],'message_id':int(x['message_id'])})
  return web.json_response({'pins':out,'next_cursor':cursor('pins',rows[-1]['id']) if more else None})
 finally:c.close()

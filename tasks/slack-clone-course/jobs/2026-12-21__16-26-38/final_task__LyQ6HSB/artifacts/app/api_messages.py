from aiohttp import web
import core
routes=web.RouteTableDef()
def limit_cur(request,name):
 v=request.query.get('limit','50')
 if v=='': v='50'
 if not isinstance(v,str) or not v.isdigit() or not 1<=int(v)<=200: core.fail(400,'invalid limit')
 cur=request.query.get('cursor','')
 last=core.dec_cursor(cur,name) if cur else None
 return int(v),last
def msgrow(mid, allow_deleted=False):
 r=core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not r: core.fail(404,'message not found')
 if r['deleted'] and not allow_deleted: core.fail(404,'message not found')
 return r
def reactions(mid):
 rows=core.db().execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()
 out=[]
 for r in rows:
  z=next((x for x in out if x['emoji']==r['emoji']),None)
  if not z: z={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(z)
  z['count']+=1; z['user_ids'].append(int(r['user_id']))
 return out
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post(request):
 cid=int(request.match_info['id']); c=core.get_channel(cid); b=await core.parse_body(request); raw=b.get('body')
 cmd=None; text=''
 if isinstance(raw,str) and raw.startswith('/') and not raw.startswith('//'):
  if len(raw)<2 or raw[1].isspace(): core.fail(400,'unknown command')
  z=raw[1:].split(None,1); cmd=z[0]; text=z[1].strip() if len(z)>1 else ''
  if cmd not in ('me','shrug','topic','invite','archive','unarchive'): core.fail(400,'unknown command')
 if c['is_archived'] and cmd!='unarchive': core.fail(423,'channel is archived')
 core.need_access(request['user']['id'],cid)
 if cmd=='me' and not text: core.fail(400,'text required')
 if cmd=='shrug': raw=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
 if cmd=='invite':
  if not core.is_ch_member(request['user']['id'],cid): core.fail(403,'forbidden')
  if not text.startswith('@') or not text[1:]: core.fail(400,'invalid invite')
  iu=core.db().execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
  if not iu or not core.db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(c['workspace_id'],iu['id'])).fetchone(): core.fail(400,'invalid invite')
  with core.tx() as x:
   if not core.is_ch_member(iu['id'],cid):
    x.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,iu['id'],core.now()))
    core.emit(x,cid,'member.joined',{'user_id':int(iu['id']),'user':core.user_obj(iu)})
  return web.json_response({'message':None,'channel':core.channel_obj(core.get_channel(cid)),'invited_user':core.user_obj(iu)},status=201)
 if cmd in ('topic','archive','unarchive'):
  if cmd=='topic':
   if not core.is_ch_member(request['user']['id'],cid) and core.role_of(request['user']['id'],c['workspace_id'])!='owner': core.fail(403,'forbidden')
   if len(text)>250: core.fail(400,'invalid topic')
   with core.tx() as x:
    x.execute('UPDATE channels SET topic=? WHERE id=?',(text,cid))
    core.emit(x,cid,'channel.updated',{'channel':core.channel_obj(core.get_channel(cid))})
  else:
   if core.role_of(request['user']['id'],c['workspace_id'])!='owner': core.fail(403,'forbidden')
   with core.tx() as x:
    changed=bool(c['is_archived']) != (cmd=='archive')
    x.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(cmd=='archive'),cid))
    if changed:
     kind='channel.archived' if cmd=='archive' else 'channel.unarchived'
     core.emit(x,cid,kind,{'channel':core.channel_obj(x.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
  return web.json_response({'message':None,'channel':core.channel_obj(core.get_channel(cid))},status=201)
 body=raw
 if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
 parent=b.get('parent_id'); pid=None
 if parent is not None:
  pid=core.as_id(parent)
  if pid is None: core.fail(400,'invalid parent')
  pr=core.db().execute('SELECT * FROM messages WHERE id=?',(pid,)).fetchone()
  if not pr or pr['deleted']: core.fail(404,'parent not found')
  if pr['channel_id']!=cid: core.fail(400,'parent channel mismatch')
 file_ids=b.get('file_ids') or []
 if not isinstance(file_ids,list) or len(set(file_ids))!=len(file_ids): core.fail(400,'invalid files')
 if file_ids:
  ids=[core.as_id(x) for x in file_ids]
  if any(x is None for x in ids): core.fail(400,'invalid files')
  qs=','.join('?'*len(ids)); fr=core.db().execute('SELECT * FROM files WHERE id IN ('+qs+')',ids).fetchall()
  if len(fr)!=len(ids) or any(x['uploader_id']!=request['user']['id'] or x['message_id'] is not None for x in fr): core.fail(400,'invalid files')
 t=core.now()
 with core.tx() as x:
  mid=x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,request['user']['id'],body,pid,t)).lastrowid
  for m in [z for z in core.resolve_mentions(body,request['user']['id'],c['workspace_id'],cid) if z != request['user']['id']]: x.execute('INSERT OR IGNORE INTO mentions VALUES(?,?)',(mid,m))
  for pos,fid in enumerate(file_ids): x.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,core.as_id(fid)))
  kind='message.reply' if pid else 'message.created'; eid,frame=core.emit(x,cid,kind,{'message':core.message_obj(x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()),**({'parent_id':pid} if pid else {})}); x.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
 return web.json_response({'message':core.message_obj(core.db().execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())},status=201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def listing(request):
 cid=int(request.match_info['id']); core.need_access(request['user']['id'],cid); n,last=limit_cur(request,'messages')
 q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
 args=[cid]
 if last: q+=' AND id<?'; args.append(last)
 rows=core.db().execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall()
 more=len(rows)>n; rows=rows[:n]
 return web.json_response({'messages':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('messages',rows[-1]['id']) if more and rows else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(request):
 parent=msgrow(int(request.match_info['id'])); core.need_access(request['user']['id'],parent['channel_id']); n,last=limit_cur(request,'replies')
 q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[parent['id']]
 if last: q+=' AND id>?'; args.append(last)
 rows=core.db().execute(q+' ORDER BY id ASC LIMIT ?',args+[n+1]).fetchall(); more=len(rows)>n; rows=rows[:n]
 return web.json_response({'replies':[core.message_obj(r) for r in rows],'next_cursor':core.enc_cursor('replies',rows[-1]['id']) if more and rows else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(request):
 r=msgrow(int(request.match_info['id']),True); c=core.get_channel(r['channel_id'])
 if c['is_archived']: core.fail(423,'channel is archived')
 if r['deleted']: core.fail(409,'message deleted')
 if r['author_id']!=request['user']['id']: core.fail(403,'forbidden')
 b=await core.parse_body(request); body=b.get('body')
 if isinstance(body,str) and body.startswith('/shrug') and not body.startswith('//'): body=(body[6:].strip()+' ' if body[6:].strip() else '')+'¯\\_(ツ)_/¯'
 if not isinstance(body,str) or not body.strip(): core.fail(400,'invalid body')
 with core.tx() as x:
  t=core.now(); x.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,t,r['id'])); x.execute('DELETE FROM mentions WHERE message_id=?',(r['id'],));
  for midx in core.resolve_mentions(body,r['author_id'],c['workspace_id'],c['id']): x.execute('INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)',(r['id'],midx))
  nr=x.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(); core.emit(x,r['channel_id'],'message.updated',{'message':core.message_obj(nr)})
 return web.json_response({'message':core.message_obj(core.db().execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone())})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(request):
 r=msgrow(int(request.match_info['id']),True); c=core.get_channel(r['channel_id'])
 if r['deleted']: return web.json_response({'deleted':True})
 if c['is_archived']: core.fail(423,'channel is archived')
 if r['author_id']!=request['user']['id'] and core.role_of(request['user']['id'],c['workspace_id'])!='owner': core.fail(403,'forbidden')
 with core.tx() as x:
  x.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],))
  core.emit(x,r['channel_id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
 return web.json_response({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(request):
 r=msgrow(int(request.match_info['id'])); c=core.get_channel(r['channel_id'])
 if c['is_archived']: core.fail(423,'channel is archived')
 core.need_access(request['user']['id'],c['id']); b=await core.parse_body(request); emoji=b.get('emoji')
 if not isinstance(emoji,str) or not emoji: core.fail(400,'invalid emoji')
 with core.tx() as x:
  exists=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji)).fetchone()
  if not exists:
   x.execute('INSERT INTO reactions VALUES(?,?,?)',(r['id'],request['user']['id'],emoji)); core.emit(x,c['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(r['id'])})
 return web.json_response({'reactions':reactions(r['id'])})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(request):
 r=msgrow(int(request.match_info['id'])); c=core.get_channel(r['channel_id'])
 if c['is_archived']: core.fail(423,'channel is archived')
 core.need_access(request['user']['id'],c['id']); emoji=request.match_info['emoji']
 with core.tx() as x:
  old=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji)).fetchone()
  if old:
   x.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],request['user']['id'],emoji)); core.emit(x,c['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':request['user']['id'],'reactions':reactions(r['id'])})
 return web.json_response({'reactions':reactions(r['id'])})

@routes.get('/api/search')
async def search(request):
 q=request.query.get('q','').strip()
 if not q: core.fail(400,'invalid query')
 n,last=limit_cur(request,'search'); uid=request['user']['id']; wid=request.query.get('workspace_id')
 if wid is not None and core.as_id(wid) is None: core.fail(400,'invalid workspace')
 rows=core.db().execute("SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE '\\' ORDER BY m.id DESC",(('%'+q.replace('%','\\%').replace('_','\\_')+'%'),)).fetchall()
 out=[]
 for r in rows:
  if last and r['id']>=last: continue
  ch=core.get_channel(r['channel_id'])
  if core.can_access(uid,r['channel_id']) and (wid is None or ch['workspace_id']==int(wid)): out.append(r)
 rows=out[:n+1]; more=len(rows)>n; rows=rows[:n]
 return web.json_response({'results':[core.message_obj(x) for x in rows],'next_cursor':core.enc_cursor('search',rows[-1]['id']) if more and rows else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(request):
 r=msgrow(int(request.match_info['id'])); c=core.get_channel(r['channel_id'])
 if c['is_archived']: core.fail(423,'channel is archived')
 core.need_access(request['user']['id'],c['id'])
 old=core.db().execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
 if old: z=old
 else:
  with core.tx() as x:
   x.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(r['id'],c['id'],request['user']['id'],core.now()))
  z=core.db().execute('SELECT * FROM pins WHERE message_id=?',(r['id'],)).fetchone()
 return web.json_response({'pin':{'message_id':int(z['message_id']),'pinned_by':int(z['pinned_by']),'pinned_at':z['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(request):
 r=msgrow(int(request.match_info['id'])); c=core.get_channel(r['channel_id'])
 if c['is_archived']: core.fail(423,'channel is archived')
 core.need_access(request['user']['id'],c['id'])
 with core.tx() as x: x.execute('DELETE FROM pins WHERE message_id=?',(r['id'],))
 return web.json_response({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def listpins(request):
 cid=int(request.match_info['id']); core.need_access(request['user']['id'],cid); n,last=limit_cur(request,'pins')
 q='SELECT * FROM pins WHERE channel_id=?'; args=[cid]
 if last: q+=' AND id<?'; args.append(last)
 rows=core.db().execute(q+' ORDER BY id DESC LIMIT ?',args+[n+1]).fetchall()
 rows=[x for x in rows if core.db().execute('SELECT 1 FROM messages WHERE id=? AND deleted=0',(x['message_id'],)).fetchone()]
 more=len(rows)>n; rows=rows[:n]
 out=[{'message':core.message_obj(msgrow(x['message_id'])),'message_id':int(x['message_id']),'pinned_by':int(x['pinned_by']),'pinned_at':x['pinned_at']} for x in rows]
 return web.json_response({'pins':out,'next_cursor':core.enc_cursor('pins',rows[-1]['id']) if more and rows else None})
@routes.get('/api/channels/{id:[0-9]+}/read')
async def getread(request):
 cid=int(request.match_info['id']); core.need_access(request['user']['id'],cid)
 return web.json_response({'read_state':core.read_state(request['user']['id'],cid)})
@routes.post('/api/channels/{id:[0-9]+}/read')
async def postread(request):
 cid=int(request.match_info['id']); core.need_access(request['user']['id'],cid); b=await core.parse_body(request); n=b.get('last_read_event_id')
 if not core.is_int(n) or n<0: core.fail(400,'invalid read state')
 old=core.read_state(request['user']['id'],cid)['last_read_event_id']
 with core.tx() as x:
  x.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=MAX(last_read_event_id,excluded.last_read_event_id)',(request['user']['id'],cid,n))
 return web.json_response({'read_state':core.read_state(request['user']['id'],cid)})

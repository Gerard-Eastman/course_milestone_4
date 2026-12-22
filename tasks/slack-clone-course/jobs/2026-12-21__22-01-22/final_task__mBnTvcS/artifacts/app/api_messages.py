from aiohttp import web
import re
from core import db,tx,parse_body,now,as_id,enc_cursor,dec_cursor,message_obj,channel_obj,role_of,can_access,ApiError,emit,resolve_mentions,user_obj,scrub_events
routes=web.RouteTableDef()

def getmsg(c,i):
    r=c.execute('SELECT * FROM messages WHERE id=?',(i,)).fetchone()
    if not r: raise ApiError(404,'message not found')
    return r
def getch(c,i):
    r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
    if not r: raise ApiError(404,'channel not found')
    return r
def need(c,u,r):
    if not can_access(c,u,r): raise ApiError(403,'forbidden')
def archived(r):
    if r['is_archived']: raise ApiError(423,'channel archived')
def lim(request):
    x=request.query.get('limit','50')
    if x=='': x='50'
    if not isinstance(x,str) or not x.isdigit() or not 1<=int(x)<=200: raise ApiError(400,'invalid limit')
    return int(x)

def command_of(raw):
    if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
    m=re.match(r'^/([^\s]*)(?:\s+(.*))?$',raw,re.S)
    if not m: return (None,None)
    return m.group(1), (m.group(2) or '').strip()

async def side_effect_command(c,r,uid,cmd,text):
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
    if cmd=='topic':
        if not (c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],uid)).fetchone() or w['owner_id']==uid): raise ApiError(403,'forbidden')
        if len(text)>250: raise ApiError(400,'invalid topic')
        with tx(c):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,r['id']))
            rr=getch(c,r['id']); emit(c,r['id'],'channel.updated',{'channel':channel_obj(rr)})
        return {'message':None,'channel':channel_obj(getch(c,r['id']))}
    if cmd=='invite':
        if not re.fullmatch(r'@[A-Za-z0-9_]+',text): raise ApiError(400,'invalid invite')
        u=c.execute('SELECT * FROM users WHERE username=?',(text[1:],)).fetchone()
        if not u or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],u['id'])).fetchone(): raise ApiError(400,'invalid invite')
        with tx(c):
            cur=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(r['id'],u['id'],now()))
            if cur.rowcount: emit(c,r['id'],'member.joined',{'user_id':int(u['id']),'user':user_obj(u)})
        return {'message':None,'channel':channel_obj(getch(c,r['id'])),'invited_user':user_obj(u)}
    if cmd in ('archive','unarchive'):
        if w['owner_id']!=uid: raise ApiError(403,'forbidden')
        val=cmd=='archive'; changed=bool(r['is_archived'])!=val
        with tx(c):
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(val),r['id']))
            if changed:
                rr=getch(c,r['id']); emit(c,r['id'],'channel.archived' if val else 'channel.unarchived',{'channel':channel_obj(rr)})
        return {'message':None,'channel':channel_obj(getch(c,r['id']))}
    return None

@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post_message(request):
    c=db(); r=getch(c,int(request.match_info['id'])); b=await parse_body(request); body=b.get('body')
    cmd,text=command_of(body)
    if r['is_archived'] and cmd!='unarchive': raise ApiError(423,'channel archived')
    if cmd=='unarchive':
        if r['is_archived']:
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
            if w['owner_id']!=request['user']['id']: raise ApiError(403,'forbidden')
        else:
            need(c,request['user']['id'],r)
    else: need(c,request['user']['id'],r)
    if cmd is not None and cmd not in ('me','shrug','topic','invite','archive','unarchive'): raise ApiError(400,'unknown command')
    if cmd in ('topic','invite','archive','unarchive'):
        out=await side_effect_command(c,r,request['user']['id'],cmd,text); c.close(); return web.json_response(out,status=201)
    if cmd=='me' and not text: raise ApiError(400,'invalid command')
    if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    elif cmd=='me': body=body
    if not isinstance(body,str) or not body.strip(): raise ApiError(400,'invalid body')
    file_ids=b.get('file_ids'); file_ids=[] if file_ids is None else file_ids
    if not isinstance(file_ids,list): raise ApiError(400,'invalid files')
    parsed=[]
    for x in file_ids:
        fid=as_id(x)
        if fid is None or fid in parsed or not c.execute('SELECT 1 FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,request['user']['id'])).fetchone(): raise ApiError(400,'invalid file')
        parsed.append(fid)
    parent=b.get('parent_id')
    if parent is not None:
        parent=as_id(parent)
        if parent is None: raise ApiError(400,'invalid parent')
        pp=getmsg(c,parent)
        if pp['deleted']: raise ApiError(404,'parent not found')
        if pp['channel_id']!=r['id']: raise ApiError(400,'parent channel mismatch')
    with tx(c):
        cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(r['id'],request['user']['id'],body,parent,now()))
        mid=cur.lastrowid
        for pos,fid in enumerate(parsed): c.execute('UPDATE files SET message_id=?,pos=? WHERE id=?',(mid,pos,fid))
        for x in resolve_mentions(c,body,request['user']['id'],r['id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,x))
        obj=message_obj(c,getmsg(c,mid)); eid,_=emit(c,r['id'],'message.reply' if parent else 'message.created',{'message':obj,**({'parent_id':parent} if parent else {})})
        c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid))
    c.close(); return web.json_response({'message':obj},status=201)

@routes.get('/api/channels/{id:[0-9]+}/messages')
async def list_messages(request):
    c=db(); r=getch(c,int(request.match_info['id'])); need(c,request['user']['id'],r); n=lim(request); cur=dec_cursor(request.query.get('cursor'),'messages')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
    args=[r['id']]
    if cur is not None: q+=' AND id<?'; args.append(cur)
    q+=' ORDER BY id DESC LIMIT ?'; args.append(n+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,x) for x in rows]
    c.close(); return web.json_response({'messages':out,'next_cursor':enc_cursor('messages',rows[-1]['id']) if more else None})

@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(request):
    c=db(); parent=getmsg(c,int(request.match_info['id']))
    if parent['deleted']: raise ApiError(404,'message not found')
    r=getch(c,parent['channel_id']); need(c,request['user']['id'],r); n=lim(request); cur=dec_cursor(request.query.get('cursor'),'replies')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[parent['id']]
    if cur is not None: q+=' AND id>?'; args.append(cur)
    q+=' ORDER BY id ASC LIMIT ?'; args.append(n+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]; out=[message_obj(c,x) for x in rows]
    c.close(); return web.json_response({'replies':out,'next_cursor':enc_cursor('replies',rows[-1]['id']) if more else None})

@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(request):
    c=db(); m=getmsg(c,int(request.match_info['id'])); r=getch(c,m['channel_id']); archived(r); need(c,request['user']['id'],r)
    if m['deleted']: raise ApiError(409,'message deleted')
    if m['author_id']!=request['user']['id']: raise ApiError(403,'forbidden')
    b=await parse_body(request); body=b.get('body')
    if not isinstance(body,str) or not body.strip(): raise ApiError(400,'invalid body')
    t=now()
    with tx(c):
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,t,m['id']))
        c.execute('DELETE FROM mentions WHERE message_id=?',(m['id'],))
        for uid in resolve_mentions(c,body,request['user']['id'],r['id']): c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(m['id'],uid))
        m=getmsg(c,m['id']); obj=message_obj(c,m); emit(c,r['id'],'message.updated',{'message':obj})
    c.close(); return web.json_response({'message':obj})

@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(request):
    c=db(); m=getmsg(c,int(request.match_info['id'])); r=getch(c,m['channel_id']); archived(r)
    if m['author_id']!=request['user']['id'] and (c.execute('SELECT owner_id FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()['owner_id']!=request['user']['id']): raise ApiError(403,'forbidden')
    if not m['deleted']:
        with tx(c):
            c.execute('UPDATE messages SET deleted=1,body=? WHERE id=?',('',m['id']))
            scrub_events(c,m)
            emit(c,r['id'],'message.deleted',{'message_id':m['id'],'parent_id':m['parent_id'],'message':{'id':m['id'],'channel_id':m['channel_id'],'parent_id':m['parent_id']}})
    c.close(); return web.json_response({'deleted':True})

def reactions(c,mid):
    out=[]
    for q in c.execute('SELECT emoji,MIN(rowid) first_row FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY first_row',(mid,)):
        ids=[int(x['user_id']) for x in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(mid,q['emoji']))]
        out.append({'emoji':q['emoji'],'count':len(ids),'user_ids':ids})
    return out

@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(request):
    c=db(); m=getmsg(c,int(request.match_info['id']))
    if m['deleted']: raise ApiError(404,'message not found')
    r=getch(c,m['channel_id']); archived(r); need(c,request['user']['id'],r); b=await parse_body(request); e=b.get('emoji')
    if not isinstance(e,str) or not e: raise ApiError(400,'invalid emoji')
    exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],request['user']['id'],e)).fetchone()
    if not exists:
        with tx(c):
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(m['id'],request['user']['id'],e))
            emit(c,r['id'],'reaction.added',{'message_id':m['id'],'emoji':e,'user_id':request['user']['id'],'reactions':reactions(c,m['id'])})
    out=reactions(c,m['id']); c.close(); return web.json_response({'reactions':out})

@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(request):
    c=db(); m=getmsg(c,int(request.match_info['id']))
    if m['deleted']: raise ApiError(404,'message not found')
    r=getch(c,m['channel_id']); archived(r); need(c,request['user']['id'],r); e=request.match_info['emoji']
    if c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],request['user']['id'],e)).fetchone():
        with tx(c):
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],request['user']['id'],e))
            emit(c,r['id'],'reaction.removed',{'message_id':m['id'],'emoji':e,'user_id':request['user']['id'],'reactions':reactions(c,m['id'])})
    out=reactions(c,m['id']); c.close(); return web.json_response({'reactions':out})

@routes.get('/api/search')
async def search(request):
    q=request.query.get('q')
    if q is None or not q.strip(): raise ApiError(400,'invalid query')
    c=db(); n=lim(request); cur=dec_cursor(request.query.get('cursor'),'search'); wid=request.query.get('workspace_id')
    if wid is not None and (not wid.isdigit() or int(wid)<=0): raise ApiError(400,'invalid workspace')
    rows=c.execute('SELECT m.*,ch.workspace_id FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ESCAPE "\\" ORDER BY m.id DESC',(('%'+q.strip().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'),)).fetchall()
    out=[]
    for x in rows:
        if cur is not None and x['id']>=cur: continue
        if wid is not None and x['workspace_id']!=int(wid): continue
        r=getch(c,x['channel_id'])
        if can_access(c,request['user']['id'],r): out.append(x)
        if len(out)>n: break
    more=len(out)>n; out=out[:n]; result=[message_obj(c,x) for x in out]
    c.close(); return web.json_response({'results':result,'next_cursor':enc_cursor('search',out[-1]['id']) if more else None})

@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(request):
    c=db(); m=getmsg(c,int(request.match_info['id']))
    if m['deleted']: raise ApiError(404,'message not found')
    r=getch(c,m['channel_id']); archived(r); need(c,request['user']['id'],r)
    p=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    if not p:
        with tx(c): c.execute('INSERT INTO pins(message_id,channel_id,pinned_by,pinned_at) VALUES(?,?,?,?)',(m['id'],r['id'],request['user']['id'],now()))
        p=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    out={'message_id':int(p['message_id']),'pinned_by':int(p['pinned_by']),'pinned_at':p['pinned_at']}
    c.close(); return web.json_response({'pin':out})

@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(request):
    c=db(); m=getmsg(c,int(request.match_info['id']))
    if m['deleted']: raise ApiError(404,'message not found')
    r=getch(c,m['channel_id']); archived(r); need(c,request['user']['id'],r)
    with tx(c): c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
    c.close(); return web.json_response({'unpinned':True})

@routes.get('/api/channels/{id:[0-9]+}/pins')
async def list_pins(request):
    c=db(); r=getch(c,int(request.match_info['id'])); need(c,request['user']['id'],r); n=lim(request); cur=dec_cursor(request.query.get('cursor'),'pins')
    q='SELECT p.id AS pin_row_id,p.message_id AS pin_message_id,p.channel_id AS pin_channel_id,p.pinned_by AS pin_pinned_by,p.pinned_at AS pin_pinned_at,m.id,m.channel_id,m.author_id,m.body,m.parent_id,m.event_id,m.created_at,m.edited_at,m.deleted FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.channel_id=? AND m.deleted=0'; args=[r['id']]
    if cur is not None: q+=' AND p.id<?'; args.append(cur)
    q+=' ORDER BY p.id DESC LIMIT ?'; args.append(n+1)
    rows=c.execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    out=[]
    for x in rows:
        out.append({'message':message_obj(c,x),'pinned_by':int(x['pin_pinned_by']),'pinned_at':x['pin_pinned_at'],'message_id':int(x['pin_message_id'])})
    c.close(); return web.json_response({'pins':out,'next_cursor':enc_cursor('pins',rows[-1]['pin_row_id']) if more else None})

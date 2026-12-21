from aiohttp import web
from core import *
routes=web.RouteTableDef()
def j(x,status=200): return web.json_response(x,status=status)
def lim(req):
    x=req.query.get('limit','50')
    if x=='': x='50'
    if not x.isdigit() or not 1<=int(x)<=200: fail(400,'invalid limit')
    return int(x)
def msg(cid,mid):
    r=CONN.execute('select * from messages where id=? and channel_id=? and deleted=0',(mid,cid)).fetchone()
    if not r: fail(404,'message not found')
    return r
def reactions(mid):
    out=[]
    for r in CONN.execute('select emoji,user_id from reactions where message_id=? order by rowid',(mid,)):
        x=next((z for z in out if z['emoji']==r['emoji']),None)
        if x is None: x={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(x)
        x['count']+=1; x['user_ids'].append(r['user_id'])
    return out
def emit_msg(c,cid,kind,m,parent=None):
    return emit(c,cid,kind,{'message':message_obj(m),**({'parent_id':parent} if parent is not None else {})})
def reactions_db(c,mid):
    out=[]
    for r in c.execute('select emoji,user_id from reactions where message_id=? order by rowid',(mid,)):
        x=next((z for z in out if z['emoji']==r['emoji']),None)
        if x is None: x={'emoji':r['emoji'],'count':0,'user_ids':[]}; out.append(x)
        x['count']+=1; x['user_ids'].append(r['user_id'])
    return out


def command_of(raw):
    try:
        if not isinstance(raw,str) or not raw.startswith('/') or raw.startswith('//'): return (None,None)
        z=raw[1:]
        if not z or z[0].isspace(): fail(400,'unknown command')
        parts=z.split(None,1); cmd=parts[0] if parts else ''
        if not cmd or cmd not in ('me','shrug','topic','invite','archive','unarchive'): fail(400,'unknown command')
        return cmd, parts[1].strip() if len(parts)>1 else ''
    except Failure: raise
    except Exception: return (None,None)
async def command_result(req,c,cmd,text):
    uid=req['user']['id']; role=role_of(uid,c['workspace_id'])
    if cmd in ('topic','invite') and not (is_ch_member(uid,c['id']) or role=='owner'): fail(403,'forbidden')
    if cmd in ('archive','unarchive') and role!='owner': fail(403,'forbidden')
    if cmd=='topic':
        if len(text)>250: fail(400,'invalid topic')
        with tx() as x:
            x.execute('update channels set topic=? where id=?',(text,c['id']))
            emit(x,c['id'],'channel.updated',{'channel':channel_obj(get_channel(c['id']))})
        return {'message':None,'channel':channel_obj(get_channel(c['id']))}
    if cmd=='invite':
        if not text.startswith('@') or len(text)<2 or not re.fullmatch(r'@[A-Za-z0-9_]+',text): fail(400,'invalid invite')
        u=CONN.execute('select * from users where username=?',(text[1:],)).fetchone()
        if not u or not role_of(u['id'],c['workspace_id']): fail(400,'invalid invite')
        if not is_ch_member(u['id'],c['id']):
            with tx() as x:
                x.execute('insert into channel_members values(?,?,?)',(c['id'],u['id'],now()))
                emit(x,c['id'],'member.joined',{'user_id':u['id'],'user':user_obj(u)})
        return {'message':None,'channel':channel_obj(get_channel(c['id'])),'invited_user':user_obj(u)}
    want=cmd=='archive'
    if bool(c['is_archived'])==want: return {'message':None,'channel':channel_obj(c)}
    with tx() as x:
        x.execute('update channels set is_archived=? where id=?',(int(want),c['id']))
        emit(x,c['id'],'channel.archived' if want else 'channel.unarchived',{'channel':channel_obj(get_channel(c['id']))})
    return {'message':None,'channel':channel_obj(get_channel(c['id']))}
@routes.post('/api/channels/{id:[0-9]+}/messages')
async def post(req):
    c=get_channel(int(req.match_info['id'])); rawb=await parse_body(req); body=rawb.get('body')
    cmd,text=command_of(body) if isinstance(body,str) else (None,None)
    if cmd=='unarchive':
        if role_of(req['user']['id'],c['workspace_id'])!='owner': fail(403,'forbidden')
    else: not_archived(c)
    need_access(req['user']['id'],c['id'])
    b=rawb
    if not isinstance(body,str) or not body.strip(): fail(400,'invalid body')
    if cmd in ('topic','invite','archive','unarchive'):
        return web.json_response(await command_result(req,c,cmd,text),status=201)
    if cmd=='shrug': body=(text+' ' if text else '')+'¯\\_(ツ)_/¯'
    if cmd=='me' and not text: fail(400,'empty command')
    fids=b.get('file_ids')
    if fids is None: fids=[]
    if not isinstance(fids,list) or len(set(map(str,fids)))!=len(fids): fail(400,'invalid file')
    frows=[]
    for fi in fids:
        fid=as_id(fi)
        if fid is None: fail(400,'invalid file')
        fr=CONN.execute('select * from files where id=?',(fid,)).fetchone()
        if not fr or fr['uploader_id']!=req['user']['id'] or fr['message_id'] is not None: fail(400,'invalid file')
        frows.append(fr)
    pid=b.get('parent_id')
    if pid is not None:
        pid=as_id(pid)
        if pid is None: fail(400,'invalid parent')
        p=CONN.execute('select * from messages where id=?',(pid,)).fetchone()
        if not p or p['deleted']: fail(404,'parent not found')
        if p['channel_id']!=c['id']: fail(400,'wrong channel')
    t=now()
    with tx() as x:
        mid=x.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(c['id'],req['user']['id'],body,pid,t)).lastrowid
        for pos,fr in enumerate(frows): x.execute('update files set message_id=?,pos=? where id=?',(mid,pos,fr['id']))
        m=x.execute('select * from messages where id=?',(mid,)).fetchone()
        for uid in resolve_mentions(x,body,req['user']['id'],c['id'],c['workspace_id']):
            if uid != req['user']['id']: x.execute('insert into mentions values(?,?)',(mid,uid))
        frame=emit_msg(x,c['id'],'message.reply' if pid is not None else 'message.created',m,pid)
        x.execute('update messages set event_id=? where id=?',(frame['event_id'],mid))
    return j({'message':message_obj(m)},201)
@routes.get('/api/channels/{id:[0-9]+}/messages')
async def listing(req):
    c=get_channel(int(req.match_info['id'])); need_access(req['user']['id'],c['id']); n=lim(req); last=dec_cursor(req.query.get('cursor'),'messages')
    q='select * from messages where channel_id=? and parent_id is null and deleted=0'
    args=[c['id']]
    if last is not None:q+=' and id<?';args.append(last)
    q+=' order by id desc limit ?';args.append(n+1)
    rows=CONN.execute(q,args).fetchall(); more=len(rows)>n; rows=rows[:n]
    return j({'messages':[message_obj(x) for x in rows],'next_cursor':enc_cursor('messages',rows[-1]['id']) if more and rows else None})
@routes.get('/api/messages/{id:[0-9]+}/replies')
async def replies(req):
    pid=int(req.match_info['id']); p=CONN.execute('select * from messages where id=?',(pid,)).fetchone()
    if not p or p['deleted']: fail(404,'message not found')
    c=get_channel(p['channel_id']); need_access(req['user']['id'],c['id']); n=lim(req); last=dec_cursor(req.query.get('cursor'),'replies')
    q='select * from messages where parent_id=? and deleted=0';args=[pid]
    if last is not None:q+=' and id>?';args.append(last)
    q+=' order by id asc limit ?';args.append(n+1)
    rows=CONN.execute(q,args).fetchall();more=len(rows)>n;rows=rows[:n]
    return j({'replies':[message_obj(x) for x in rows],'next_cursor':enc_cursor('replies',rows[-1]['id']) if more and rows else None})
@routes.patch('/api/messages/{id:[0-9]+}')
async def edit(req):
    r=CONN.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'message not found')
    c=get_channel(r['channel_id']);not_archived(c)
    if r['author_id']!=req['user']['id']:fail(403,'forbidden')
    if r['deleted']:fail(409,'deleted')
    b=await parse_body(req);body=b.get('body')
    if not isinstance(body,str) or not body.strip():fail(400,'invalid body')
    with tx() as x:
        x.execute('update messages set body=?,edited_at=? where id=?',(body,now(),r['id']))
        x.execute('delete from mentions where message_id=?',(r['id'],))
        for uid in resolve_mentions(x,body,req['user']['id'],c['id'],c['workspace_id']):
            if uid != req['user']['id']: x.execute('insert into mentions values(?,?)',(r['id'],uid))
        m=x.execute('select * from messages where id=?',(r['id'],)).fetchone();emit_msg(x,c['id'],'message.updated',m)
    return j({'message':message_obj(m)})
@routes.delete('/api/messages/{id:[0-9]+}')
async def delete(req):
    r=CONN.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'message not found')
    c=get_channel(r['channel_id']);not_archived(c)
    role=role_of(req['user']['id'],c['workspace_id'])
    if r['author_id']!=req['user']['id'] and role!='owner':fail(403,'forbidden')
    if not r['deleted']:
        with tx() as x:
            x.execute('update messages set deleted=1 where id=?',(r['id'],))
            emit(x,c['id'],'message.deleted',{'message_id':r['id'],'parent_id':r['parent_id'],'message':{'id':r['id'],'channel_id':r['channel_id'],'parent_id':r['parent_id']}})
    return j({'deleted':True})
@routes.post('/api/messages/{id:[0-9]+}/reactions')
async def add_reaction(req):
    r=CONN.execute('select * from messages where id=? and deleted=0',(int(req.match_info['id']),)).fetchone()
    if not r:fail(404,'message not found')
    c=get_channel(r['channel_id']);not_archived(c);need_access(req['user']['id'],c['id']);b=await parse_body(req);e=b.get('emoji')
    if not isinstance(e,str) or not e:fail(400,'invalid emoji')
    old=CONN.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],e)).fetchone()
    if not old:
        with tx() as x:
            x.execute('insert into reactions values(?,?,?)',(r['id'],req['user']['id'],e)); emit(x,c['id'],'reaction.added',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':reactions_db(x,r['id'])})
    return j({'reactions':reactions(r['id'])})
@routes.delete('/api/messages/{id:[0-9]+}/reactions/{emoji}')
async def remove_reaction(req):
    r=CONN.execute('select * from messages where id=? and deleted=0',(int(req.match_info['id']),)).fetchone()
    if not r:fail(404,'message not found')
    c=get_channel(r['channel_id']);not_archived(c);need_access(req['user']['id'],c['id']);e=req.match_info['emoji']
    old=CONN.execute('select 1 from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],e)).fetchone()
    if old:
        with tx() as x:
            x.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(r['id'],req['user']['id'],e));emit(x,c['id'],'reaction.removed',{'message_id':r['id'],'emoji':e,'user_id':req['user']['id'],'reactions':reactions_db(x,r['id'])})
    return j({'reactions':reactions(r['id'])})

@routes.get('/api/search')
async def search(req):
    q=req.query.get('q','').strip()
    if not q: fail(400,'query required')
    n=lim(req); last=dec_cursor(req.query.get('cursor'),'search'); wid=req.query.get('workspace_id')
    if wid is not None:
        wid=as_id(wid)
        if wid is None: fail(400,'invalid workspace')
        if not role_of(req['user']['id'],wid): return j({'results':[],'next_cursor':None})
    pat='%'+q.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
    rows=CONN.execute("select m.* from messages m join channels c on c.id=m.channel_id where m.deleted=0 and m.body like ? escape '\\' and m.id<? order by m.id desc limit ?",(pat,last or 9223372036854775807,n+1)).fetchall()
    rows=[r for r in rows if can_access(req['user']['id'],r['channel_id']) and (wid is None or r['channel_id'] in [x['id'] for x in CONN.execute('select id from channels where workspace_id=?',(wid,))])]
    more=len(rows)>n;rows=rows[:n]
    return j({'results':[message_obj(x) for x in rows],'next_cursor':enc_cursor('search',rows[-1]['id']) if more and rows else None})
@routes.post('/api/messages/{id:[0-9]+}/pin')
async def pin(req):
    r=CONN.execute('select * from messages where id=? and deleted=0',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'message not found')
    c=get_channel(r['channel_id']);not_archived(c);need_access(req['user']['id'],c['id'])
    x=CONN.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    if not x:
        with tx() as z:z.execute('insert into pins(message_id,channel_id,pinned_by,pinned_at) values(?,?,?,?)',(r['id'],c['id'],req['user']['id'],now()))
        x=CONN.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
    return j({'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
@routes.delete('/api/messages/{id:[0-9]+}/pin')
async def unpin(req):
    r=CONN.execute('select * from messages where id=?',(int(req.match_info['id']),)).fetchone()
    if not r or r['deleted']: fail(404,'message not found')
    c=get_channel(r['channel_id']);not_archived(c);need_access(req['user']['id'],c['id'])
    with tx() as z:z.execute('delete from pins where message_id=?',(r['id'],))
    return j({'unpinned':True})
@routes.get('/api/channels/{id:[0-9]+}/pins')
async def pins(req):
    c=get_channel(int(req.match_info['id']));need_access(req['user']['id'],c['id']);n=lim(req);last=dec_cursor(req.query.get('cursor'),'pins')
    q='select p.id as pin_id,p.message_id,p.pinned_by,p.pinned_at,m.* from pins p join messages m on m.id=p.message_id where p.channel_id=? and m.deleted=0';a=[c['id']]
    if last is not None:q+=' and p.id<?';a.append(last)
    q+=' order by p.id desc limit ?';a.append(n+1);rows=CONN.execute(q,a).fetchall();more=len(rows)>n;rows=rows[:n]
    return j({'pins':[{'message':message_obj(x),'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':enc_cursor('pins',rows[-1]['pin_id']) if more and rows else None})

from core import resolve_mentions
_base_message_obj=message_obj
def message_obj(r):
    z=_base_message_obj(r)
    z['mentions']=[x for x in z.get('mentions',[]) if x!=r['author_id']]
    return z
def resolve_mentions(c,body,author,cid,wid):
    out=[]
    for token in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        base=token.split('-',1)[0]
        g=CONN.execute('select id from groups where workspace_id=? and handle=?',(wid,token)).fetchone()
        if g:
            ids=[x['user_id'] for x in CONN.execute('select user_id from group_members where group_id=? order by rowid',(g['id'],))]
        elif base=='channel':
            ids=[x['user_id'] for x in CONN.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,))]
        elif base=='here':
            ids=[x['user_id'] for x in CONN.execute('select cm.user_id from channel_members cm join presence p on p.user_id=cm.user_id where cm.channel_id=? group by cm.user_id order by min(cm.rowid)',(cid,))]
        else:
            u=CONN.execute('select id from users where username=?',(base,)).fetchone()
            ids=[u['id']] if u else []
        for uid in ids:
            if uid!=author and uid not in out: out.append(uid)
    return out

def resolve_mentions(c,body,author,cid,wid):
    vals=[]
    for token in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        base=token.split('-',1)[0]
        g=c.execute('select id from groups where workspace_id=? and handle=?',(wid,token)).fetchone()
        if g: ids=[x['user_id'] for x in c.execute('select user_id from group_members where group_id=? order by rowid',(g['id'],))]
        elif base=='channel': ids=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,))]
        elif base=='here': ids=[x['user_id'] for x in c.execute('select cm.user_id from channel_members cm join presence p on p.user_id=cm.user_id where cm.channel_id=? group by cm.user_id order by min(cm.rowid)',(cid,))]
        else:
            u=c.execute('select id from users where username=?',(base,)).fetchone(); ids=[u['id']] if u and role_of(u['id'],wid) else []
        for uid in ids:
            if uid != author and uid not in vals: vals.append(uid)
    return vals

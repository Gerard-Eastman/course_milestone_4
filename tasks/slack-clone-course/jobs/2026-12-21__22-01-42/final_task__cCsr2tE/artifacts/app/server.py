import os,sys,asyncio,json,traceback,sqlite3,uuid
from aiohttp import web
from core import db,Failure,head,as_id,can_reach
import notify
import api_auth, api_workspaces, api_channels, api_messages, api_features, api_static
NODE_ID=int(os.environ.get('NODE_ID','0')); PORT=int(os.environ.get('PORT','8000'))
PUBLIC={'/api/health','/api/auth/register','/api/auth/login'}
@web.middleware
async def mw(req,handler):
    if req.path.startswith('/api/') and req.path not in PUBLIC:
        auth=req.headers.get('Authorization','')
        supplied=auth[7:] if auth.lower().startswith('bearer ') and auth[7:] else (req.query.get('token','') if req.path=='/api/ws' else '')
        if not supplied: return web.json_response({'error':'unauthorized'},status=401)
        c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(supplied,)).fetchone(); c.close()
        if not r:return web.json_response({'error':'unauthorized'},status=401)
        req['user']=r
    try:return await handler(req)
    except Failure as e:return web.json_response({'error':e.msg},status=e.status)
    except web.HTTPException as e:return web.json_response({'error':e.reason},status=e.status)
    except Exception as e:
        traceback.print_exc()
        return web.json_response({'error':'internal: '+repr(e)},status=500)
async def health(req): return web.json_response({'status':'ok','node_id':NODE_ID})
SOCKETS={}
ALL=set()
WAKE=asyncio.Event()
async def ws(req):
    conn_id=str(NODE_ID)+':'+uuid.uuid4().hex
    pc=db(); pc.execute('insert into presence(conn_id,user_id,node_id) values(?,?,?)',(conn_id,req['user']['id'],NODE_ID)); pc.close()
    w=web.WebSocketResponse()
    await w.prepare(req)
    q=asyncio.Queue()
    state={'channels':{},'queue':q}
    SOCKETS[w]=state
    ALL.add(w)
    async def writer():
        while True:
            frame=await q.get()
            if frame is None: return
            await w.send_str(json.dumps(frame,separators=(',',':')))
    wt=asyncio.create_task(writer())
    try:
        async for msg in w:
            if msg.type!=web.WSMsgType.TEXT: continue
            try: data=json.loads(msg.data)
            except Exception:
                await q.put({'type':'error','error':'invalid JSON'}); continue
            if not isinstance(data,dict) or data.get('type') not in ('subscribe','resume'):
                await q.put({'type':'error','error':'unknown type'}); continue
            raw_cid=data.get('channel_id')
            cid=as_id(raw_cid)
            if cid is None:
                e={'type':'error','error':'invalid channel_id'}
                if isinstance(raw_cid,(int,float)) and not isinstance(raw_cid,bool): e['channel_id']=raw_cid
                await q.put(e); continue
            c=db(); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:
                c.close(); await q.put({'type':'error','error':'unknown channel','channel_id':cid}); continue
            allowed=can_reach(c,ch,req['user']['id'])
            if not allowed:
                c.close(); await q.put({'type':'error','error':'forbidden','channel_id':cid}); continue
            if data['type']=='subscribe':
                h=head(c,cid)
                if cid not in state['channels']: state['channels'][cid]=h
                c.close()
                await q.put({'type':'subscribed','channel_id':cid,'head_event_id':h})
                continue
            k=data.get('since_event_id')
            if not isinstance(k,int) or isinstance(k,bool):
                c.close(); await q.put({'type':'error','error':'invalid since_event_id','channel_id':cid}); continue
            h=head(c,cid)
            er=max(1,h-999)
            if k+1<er: await q.put({'type':'resume.gap','channel_id':cid,'earliest_event_id':er})
            rows=c.execute('select payload from events where channel_id=? and event_id>=? order by event_id',(cid,max(k+1,er))).fetchall()
            state['channels'][cid]=h
            c.close()
            for row in rows: await q.put(json.loads(row['payload']))
            await q.put({'type':'resumed','channel_id':cid,'head_event_id':h})
    finally:
        SOCKETS.pop(w,None); ALL.discard(w); await q.put(None); wt.cancel(); pc=db(); pc.execute('delete from presence where conn_id=?',(conn_id,)); pc.close()
    return w
async def tail_loop():
    c=db()
    pos=c.execute('select coalesce(max(seq),0) n from events').fetchone()['n']; c.close()
    while True:
        try:
            c=db()
            rows=c.execute('select seq,channel_id,event_id,payload from events where seq>? order by seq',(pos,)).fetchall()
            for r in rows:
                pos=r['seq']; frame=json.loads(r['payload'])
                if r['channel_id']==0:
                    for sock in list(ALL):
                        st=SOCKETS.get(sock)
                        if st: await st['queue'].put(frame)
                else:
                    for state in list(SOCKETS.values()):
                        if r['channel_id'] in state['channels'] and r['event_id']>state['channels'][r['channel_id']]:
                            state['channels'][r['channel_id']]=r['event_id']
                            await state['queue'].put(frame)
            c.close()
        except Exception:
            try: c.close()
            except Exception: pass
        try: await asyncio.wait_for(WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        WAKE.clear()
async def on_startup(app):
    app['tailer']=asyncio.create_task(tail_loop())
    app['notify']=notify.start(WAKE.set)
async def on_cleanup(app):
    app['tailer'].cancel()
async def index(req):
    path='/app/static/index.html'
    if not os.path.exists(path): return web.Response(text='<html><body>Huddle</body></html>',content_type='text/html')
    return web.Response(text=open(path).read(),content_type='text/html')
def app():
    if notify.publish not in __import__('core').ON_COMMIT:
        __import__('core').ON_COMMIT.extend([WAKE.set,notify.publish])
    a=web.Application(middlewares=[mw],client_max_size=67108864)
    a.on_startup.append(on_startup)
    a.on_cleanup.append(on_cleanup)
    a.router.add_get('/api/health',health)
    a.router.add_post('/api/auth/register',api_auth.register)
    a.router.add_post('/api/auth/login',api_auth.login)
    a.router.add_get('/api/auth/me',api_auth.me)
    a.router.add_get('/api/users/{id:[0-9]+}',api_auth.get_user)
    a.router.add_post('/api/workspaces',api_workspaces.create_workspace)
    a.router.add_get('/api/workspaces',api_workspaces.list_workspaces)
    a.router.add_get('/api/workspaces/{slug}/members',api_workspaces.list_members)
    a.router.add_get('/api/workspaces/{slug}',api_workspaces.workspace_detail)
    a.router.add_patch('/api/channels/{id:[0-9]+}',api_channels.patch_channel)
    a.router.add_post('/api/channels/{id:[0-9]+}/leave',api_channels.leave)
    a.router.add_get('/api/channels/{id:[0-9]+}/members',api_channels.channel_members)
    a.router.add_post('/api/channels/{id:[0-9]+}/archive',api_channels.archive)
    a.router.add_post('/api/channels/{id:[0-9]+}/unarchive',api_channels.unarchive)
    a.router.add_patch('/api/workspaces/{slug}',api_workspaces.patch_workspace)
    a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',api_workspaces.patch_member)
    a.router.add_post('/api/workspaces/{slug}/channels',api_channels.create_channel)
    a.router.add_post('/api/workspaces/{slug}/transfer_ownership',api_workspaces.transfer_ownership)
    a.router.add_post('/api/workspaces/{slug}/invitations',api_workspaces.create_invitation)
    a.router.add_get('/api/workspaces/{slug}/invitations',api_workspaces.list_invitations)
    a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',api_workspaces.revoke_invitation)
    a.router.add_post('/api/invitations/{code}/accept',api_workspaces.accept_invitation)
    a.router.add_post('/api/channels/{id:[0-9]+}/join',api_channels.join)
    a.router.add_post('/api/dms',api_features.create_dm)
    a.router.add_get('/api/workspaces/{slug}/groups',api_features.list_groups)
    a.router.add_post('/api/workspaces/{slug}/groups',api_features.create_group)
    a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',api_features.patch_group)
    a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',api_features.delete_group)
    a.router.add_post('/api/files',api_features.upload_file)
    a.router.add_patch('/api/users/me',api_features.patch_me)
    a.router.add_get('/api/files/{id:[0-9]+}',api_features.get_file)
    a.router.add_get('/api/files/{id:[0-9]+}/download',api_features.download_file)
    a.router.add_post('/api/channels/{id:[0-9]+}/messages',api_messages.post_message)
    a.router.add_get('/api/channels/{id:[0-9]+}/messages',api_messages.list_messages)
    a.router.add_get('/api/messages/{id:[0-9]+}/replies',api_messages.list_replies)
    a.router.add_patch('/api/messages/{id:[0-9]+}',api_messages.edit_message)
    a.router.add_delete('/api/messages/{id:[0-9]+}',api_messages.delete_message)
    a.router.add_post('/api/messages/{id:[0-9]+}/reactions',api_messages.add_reaction)
    a.router.add_delete('/api/messages/{id:[0-9]+}/reactions/{emoji}',api_messages.remove_reaction)
    a.router.add_get('/api/search',api_messages.search)
    a.router.add_post('/api/messages/{id:[0-9]+}/pin',api_messages.pin)
    a.router.add_delete('/api/messages/{id:[0-9]+}/pin',api_messages.unpin)
    a.router.add_get('/api/channels/{id:[0-9]+}/pins',api_messages.list_pins)
    a.router.add_get('/api/channels/{id:[0-9]+}/read',api_channels.get_read)
    a.router.add_post('/api/channels/{id:[0-9]+}/read',api_channels.post_read)
    a.router.add_get('/api/ws',ws)
    a.router.add_get('/static/{name}',api_static.static_file)
    a.router.add_get('/',index)
    return a
if __name__=='__main__':
    c=db()
    with open('/app/schema.sql') as f:
        for q in f.read().split(';'):
            if q.strip(): c.execute(q)
    c.close()
    web.run_app(app(),host='127.0.0.1',port=PORT)

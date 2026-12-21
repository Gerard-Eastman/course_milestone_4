from aiohttp import web
import core, secrets, os, json, re
from zoneinfo import ZoneInfo
routes=web.RouteTableDef()
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    r=core.db().execute('SELECT * FROM users WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: core.fail(404,'user not found')
    return web.json_response({'user':core.user_obj(r)})
@routes.patch('/api/users/me')
async def patch_me(req):
    b=core.parse_body(await req.read())
    limits={'display_name':80,'timezone':64,'avatar_url':500,'status_text':100,'status_emoji':64}
    for k,v in b.items():
        if k not in limits: continue
        if not isinstance(v,str): core.fail(400,'invalid profile')
        if len(v)>limits[k] or (k=='display_name' and (not v.strip() or len(v)<1)): core.fail(400,'invalid profile')
        if k=='timezone':
            if not v or len(v)>64:
                core.fail(400,'invalid timezone')
            try: ZoneInfo(v)
            except Exception: core.fail(400,'invalid timezone')
    vals=[]; args=[]
    for k in limits:
        if k in b: vals.append(k+'=?'); args.append(b[k])
    if vals:
        with core.tx() as c:
            c.execute('UPDATE users SET '+','.join(vals)+' WHERE id=?',args+[req['user']['id']])
            r=c.execute('SELECT * FROM users WHERE id=?',(req['user']['id'],)).fetchone()
            c.execute('INSERT INTO events(channel_id,event_id,kind,payload) VALUES(0,COALESCE((SELECT MAX(event_id)+1 FROM events WHERE channel_id=0),1),?,?)',('user.updated',json.dumps({'type':'user.updated','user':core.user_obj(r)})))
    r=core.db().execute('SELECT * FROM users WHERE id=?',(req['user']['id'],)).fetchone()
    return web.json_response({'user':core.user_obj(r)})

@routes.post('/api/dms')
async def dm(req):
    b=core.parse_body(await req.read()); other=core.as_id(b.get('user_id'))
    if other is None or other==req['user']['id']: core.fail(400,'invalid user_id')
    if not core.db().execute('SELECT 1 FROM users WHERE id=?',(other,)).fetchone(): core.fail(404,'user not found')
    a=req['user']['id']; lo,hi=sorted((a,other))
    shared=core.db().execute('SELECT MIN(m1.workspace_id) wid FROM members m1 JOIN members m2 ON m2.workspace_id=m1.workspace_id WHERE m1.user_id=? AND m2.user_id=?',(a,other)).fetchone()['wid'] or 0
    r=core.db().execute('SELECT channel_id FROM dms WHERE user1_id=? AND user2_id=?',(lo,hi)).fetchone()
    if r: return web.json_response({'channel_id':r['channel_id']})
    with core.tx() as c:
        c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(shared,'dm:'+str(lo)+':'+str(hi),1,1,'',0,a,core.now()))
        cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO dms(channel_id,user1_id,user2_id) VALUES(?,?,?)',(cid,lo,hi))
        c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?),(?,?,?)',(cid,lo,core.now(),cid,hi,core.now()))
    return web.json_response({'channel_id':cid})
@routes.post('/api/files')
async def upload(req):
    if not req.content_type.startswith('multipart/'): core.fail(400,'multipart required')
    try: form=await req.post()
    except Exception: core.fail(400,'invalid multipart')
    part=form.get('file')
    if not isinstance(part,web.FileField): core.fail(400,'file required')
    data=part.file.read()
    if len(data)>10485760: core.fail(413,'file too large')
    name=part.filename or 'file'; ct=part.content_type or 'application/octet-stream'; t=core.now()
    os.makedirs('/app/data/files',exist_ok=True)
    with core.tx() as c:
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at) VALUES(?,?,?,?,?,?)',(req['user']['id'],name,ct,len(data),data,t))
        fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        open('/app/data/files/'+str(fid),'wb').write(data)
        r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    return web.json_response({'file':core.file_obj(r)},status=201)

@routes.get('/api/files/{id:[0-9]+}')
async def file_meta(req):
    r=core.db().execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: core.fail(404,'file not found')
    if r['uploader_id']!=req['user']['id']: core.fail(403,'forbidden')
    return web.json_response({'file':core.file_obj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download(req):
    r=core.db().execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: core.fail(404,'file not found')
    if r['uploader_id']!=req['user']['id']: core.fail(403,'forbidden')
    safe=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+safe+'"'})
def group_obj(r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in core.db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],)).fetchall()]}
def valid_group_input(b,wid,partial=False):
    if not partial:
        h=b.get('handle')
        if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): core.fail(400,'invalid handle')
    else: h=None
    name=b.get('name',None)
    if name is not None and (not isinstance(name,str) or not name.strip() or len(name)>80): core.fail(400,'invalid name')
    ids=b.get('user_ids',None)
    if ids is not None:
        if not isinstance(ids,list): core.fail(400,'invalid user_ids')
        out=[]
        for x in ids:
            i=core.as_id(x)
            if i is None or not core.db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,i)).fetchone(): core.fail(400,'invalid user_ids')
            if i not in out: out.append(i)
        ids=out
    return h,name,ids
@routes.get('/api/workspaces/{slug}/groups')
async def groups_get2(req):
    w=core.get_ws(req.match_info['slug'])
    if not core.role_of(req['user']['id'],w['id']): core.fail(403,'forbidden')
    return web.json_response({'groups':[group_obj(r) for r in core.db().execute('SELECT * FROM groups_tbl WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()]})
@routes.post('/api/workspaces/{slug}/groups')
async def groups_create2(req):
    w=core.get_ws(req.match_info['slug'])
    if not core.role_of(req['user']['id'],w['id']): core.fail(403,'forbidden')
    b=core.parse_body(await req.read()); h,name,ids=valid_group_input(b,w['id'])
    if name is None: name=h
    with core.tx() as c:
        c.execute('INSERT INTO groups_tbl(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,name,req['user']['id']))
        gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        for i in ids or []: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,i))
        r=c.execute('SELECT * FROM groups_tbl WHERE id=?',(gid,)).fetchone()
    return web.json_response({'group':group_obj(r)},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def group_patch(req):
    w=core.get_ws(req.match_info['slug']); h=req.match_info['handle']
    r=core.db().execute('SELECT * FROM groups_tbl WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone()
    if not r: core.fail(404,'group not found')
    if r['creator_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
    b=core.parse_body(await req.read()); _,name,ids=valid_group_input(b,w['id'],True)
    with core.tx() as c:
        if name is not None: c.execute('UPDATE groups_tbl SET name=? WHERE id=?',(name,r['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for i in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],i))
        r=c.execute('SELECT * FROM groups_tbl WHERE id=?',(r['id'],)).fetchone()
    return web.json_response({'group':group_obj(r)})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def group_delete(req):
    w=core.get_ws(req.match_info['slug']); r=core.db().execute('SELECT * FROM groups_tbl WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if r and r['creator_id']!=req['user']['id'] and w['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
    if r:
        with core.tx() as c:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],)); c.execute('DELETE FROM groups_tbl WHERE id=?',(r['id'],))
    return web.json_response({'deleted':True})

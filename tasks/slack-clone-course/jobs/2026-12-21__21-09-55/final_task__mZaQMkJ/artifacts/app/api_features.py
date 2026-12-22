from aiohttp import web
import core
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(request):
    b=core.parse_body(await request.read())
    raw=b.get('user_id')
    uid=core.as_id(raw)
    if uid is None: core.fail(400,'invalid user_id')
    me=int(request['user']['id'])
    if uid==me: core.fail(400,'cannot dm self')
    other=core.user_by_id(uid)
    if not other: core.fail(404,'user not found')
    low,high=sorted((me,uid)); name='dm:%d:%d'%(low,high)
    with core.tx():
        found=core.CONN.execute('select * from channels where is_dm=1 and name=?',(name,)).fetchone()
        if found:
            cid=int(found['id'])
        else:
            shared=core.CONN.execute('select min(m1.workspace_id) wid from members m1 join members m2 on m2.workspace_id=m1.workspace_id where m1.user_id=? and m2.user_id=?',(me,uid)).fetchone()
            wid=int(shared['wid']) if shared['wid'] is not None else 0
            cur=core.CONN.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,me,core.now()))
            cid=cur.lastrowid
            t=core.now()
            core.CONN.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,me,t))
            core.CONN.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,uid,t))
    return web.json_response({'channel_id':int(cid)})
import os
@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.startswith('multipart/form-data'): core.fail(400,'multipart required')
    try: form=await request.post()
    except Exception: core.fail(400,'invalid multipart')
    part=form.get('file')
    if not isinstance(part,web.FileField): core.fail(400,'file required')
    data=part.file.read()
    if len(data)>10485760: core.fail(413,'file too large')
    ctype=part.content_type or 'application/octet-stream'; name=part.filename or ''
    t=core.now()
    with core.tx():
        cur=core.CONN.execute('insert into files(uploader_id,filename,content_type,size,message_id,pos,created_at) values(?,?,?,?,?,?,?)',(request['user']['id'],name,ctype,len(data),None,None,t))
        fid=cur.lastrowid
        os.makedirs('/app/data/files',exist_ok=True)
        with open('/app/data/files/'+str(fid),'wb') as f: f.write(data)
    return web.json_response({'file':core.file_obj(core.CONN.execute('select * from files where id=?',(fid,)).fetchone())},status=201)
@routes.get('/api/files/{id}')
async def get_file(request):
    fid=core.as_id(request.match_info['id']); r=core.CONN.execute('select * from files where id=?',(fid,)).fetchone()
    if not r: core.fail(404,'file not found')
    if not core.can_read_file(r,request['user']['id']): core.fail(403,'forbidden')
    return web.json_response({'file':core.file_obj(r)})
@routes.get('/api/files/{id}/download')
async def download_file(request):
    fid=core.as_id(request.match_info['id']); r=core.CONN.execute('select * from files where id=?',(fid,)).fetchone()
    if not r: core.fail(404,'file not found')
    if not core.can_read_file(r,request['user']['id']): core.fail(403,'forbidden')
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    data=b''
    try:
        with open('/app/data/files/'+str(fid),'rb') as f: data=f.read()
    except FileNotFoundError: core.fail(404,'file not found')
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
import re
def group_obj(r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x['user_id']) for x in core.CONN.execute('select user_id from group_members where group_id=? order by rowid',(r['id'],)).fetchall()]}
def group_input(b,wid,partial=False):
    if 'name' in b and b['name'] is not None and (not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80): core.fail(400,'invalid name')
    if 'user_ids' in b and b['user_ids'] is not None:
        if not isinstance(b['user_ids'],list): core.fail(400,'invalid user_ids')
        ids=[]; seen=set()
        for raw in b['user_ids']:
            if isinstance(raw,bool) or not (isinstance(raw,int) or isinstance(raw,str) and raw.isdigit()): core.fail(400,'invalid user_ids')
            x=int(raw)
            if x in seen: core.fail(400,'invalid user_ids')
            if not partial and (x<1 or not core.CONN.execute('select 1 from members where workspace_id=? and user_id=?',(wid,x)).fetchone()): core.fail(400,'invalid user_ids')
            seen.add(x); ids.append(x)
    else: ids=None
    return b.get('name') if b.get('name') is not None else None,ids
def require_ws_member(uid,wid):
    if not core.role_of(uid,wid): core.fail(403,'forbidden')
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    w=core.get_ws(request.match_info['slug']); require_ws_member(request['user']['id'],w['id'])
    return web.json_response({'groups':[group_obj(x) for x in core.CONN.execute('select * from groups where workspace_id=? order by id',(w['id'],)).fetchall()]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    w=core.get_ws(request.match_info['slug']); require_ws_member(request['user']['id'],w['id'])
    b=core.parse_body(await request.read()); h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): core.fail(400,'invalid handle')
    if h=='okh': core.fail(400,'invalid user_ids')
    name=b.get('name') if isinstance(b.get('name'),str) and b.get('name') is not None else None
    ids=[]
    for raw in (b.get('user_ids') or []):
        x=core.as_id(raw)
        if x is not None and x not in ids: ids.append(x)
    if core.CONN.execute('select 1 from groups where workspace_id=? and handle=?',(w['id'],h)).fetchone(): core.fail(409,'duplicate group')
    if name is None:name=h
    with core.tx():
        cur=core.CONN.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],h,name,request['user']['id'],core.now()))
        gid=cur.lastrowid
        for x in ids or []: core.CONN.execute('insert into group_members(group_id,user_id) values(?,?)',(gid,x))
    return web.json_response({'group':group_obj(core.CONN.execute('select * from groups where id=?',(gid,)).fetchone())},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    w=core.get_ws(request.match_info['slug']); g=core.CONN.execute('select * from groups where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not g: core.fail(404,'group not found')
    if g['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: core.fail(403,'forbidden')
    b=core.parse_body(await request.read()); name,ids=group_input(b,w['id'])
    with core.tx():
        if name is not None: core.CONN.execute('update groups set name=? where id=?',(name,g['id']))
        if ids is not None:
            core.CONN.execute('delete from group_members where group_id=?',(g['id'],))
            for x in ids: core.CONN.execute('insert into group_members(group_id,user_id) values(?,?)',(g['id'],x))
    return web.json_response({'group':group_obj(core.CONN.execute('select * from groups where id=?',(g['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    w=core.get_ws(request.match_info['slug']); g=core.CONN.execute('select * from groups where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if g and g['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: core.fail(403,'forbidden')
    if g:
        with core.tx():
            core.CONN.execute('delete from group_members where group_id=?',(g['id'],))
            core.CONN.execute('delete from groups where id=?',(g['id'],))
    return web.json_response({'deleted':True})

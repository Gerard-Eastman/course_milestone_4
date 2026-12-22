from aiohttp import web
import os, re
from core import db,tx,now,parse_body,as_id,file_obj,can_read_file
routes=web.RouteTableDef()
def err(s,m):
    cls={400:web.HTTPBadRequest,403:web.HTTPForbidden,404:web.HTTPNotFound,409:web.HTTPConflict}.get(s,web.HTTPBadRequest)
    raise cls(text='{"error":"'+m+'"}',content_type='application/json')
@routes.post('/api/dms')
async def create_dm(request):
    x=parse_body(await request.read())
    if 'user_id' not in x: err(400,'invalid user_id')
    uid=as_id(x.get('user_id'))
    if uid is None or uid==request['user']['id']: err(400,'invalid user_id')
    c=db(); target=c.execute('SELECT id FROM users WHERE id=?',(uid,)).fetchone()
    if not target: err(404,'unknown user')
    low,high=sorted((request['user']['id'],uid)); name=f'dm:{low}:{high}'
    with tx(c):
        old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if old:
            cid=old['id']
        else:
            shared=c.execute('''SELECT MIN(m1.workspace_id) FROM members m1 JOIN members m2
                ON m1.workspace_id=m2.workspace_id WHERE m1.user_id=? AND m2.user_id=?''',(request['user']['id'],uid)).fetchone()[0] or 0
            c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(shared,name,1,1,'',0,request['user']['id'],now()))
            cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,request['user']['id'],now()))
            c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,now()))
    c.close()
    return web.json_response({'channel_id':int(cid)})

@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.startswith('multipart/form-data'):
        err(400,'multipart required')
    try: form=await request.post()
    except Exception: err(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField) or not f.filename: err(400,'file required')
    data=f.file.read()
    if len(data)>10485760: raise web.HTTPRequestEntityTooLarge(max_size=10485760,actual_size=len(data),text='{"error":"file too large"}',content_type='application/json')
    c=db(); os.makedirs('/app/data/files',exist_ok=True); created=now()
    with tx(c):
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?)',(request['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),None,None,created))
        fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
    r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); c.close()
    return web.json_response({'file':file_obj(r)},status=201)
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
    c=db(); r=c.execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r: err(404,'not found')
    if not can_read_file(c,r,request['user']['id']): err(403,'forbidden')
    o=file_obj(r); c.close(); return web.json_response({'file':o})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(request):
    c=db(); r=c.execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r: err(404,'not found')
    if not can_read_file(c,r,request['user']['id']): err(403,'forbidden')
    c.close()
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    path='/app/data/files/'+str(r['id'])
    try: data=open(path,'rb').read()
    except FileNotFoundError: data=b''
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})

import re
def group_obj(c,r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x[0]) for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]}
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w: err(404,'not found')
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],request['user']['id'])).fetchone(): err(403,'forbidden')
    rows=c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall(); out=[group_obj(c,r) for r in rows]; c.close()
    return web.json_response({'groups':out})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    x=parse_body(await request.read()); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w: err(404,'not found')
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],request['user']['id'])).fetchone(): err(403,'forbidden')
    h=x.get('handle'); name=x.get('name'); users=x.get('user_ids')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): err(400,'invalid handle')
    if name is None: name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80: err(400,'invalid name')
    if users is None: users=[]
    if not isinstance(users,list): err(400,'invalid user_ids')
    ids=[]
    for z in users:
        uid=as_id(z)
        if uid is None or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): err(400,'invalid user_ids')
        if uid not in ids: ids.append(uid)
    try:
        with tx(c):
            c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,request['user']['id'],now()))
            gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            for uid in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,uid))
    except Exception as e:
        if 'UNIQUE' in str(e): err(409,'group exists')
        raise
    r=c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone(); out=group_obj(c,r); c.close()
    return web.json_response({'group':out},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    x=parse_body(await request.read()); c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w: err(404,'not found')
    g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not g: err(404,'not found')
    if g['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: err(403,'forbidden')
    if 'name' in x and x['name'] is not None and (not isinstance(x['name'],str) or not x['name'].strip() or len(x['name'])>80): err(400,'invalid name')
    if 'user_ids' in x:
        users=x['user_ids']
        if not isinstance(users,list): err(400,'invalid user_ids')
        ids=[]
        for z in users:
            uid=as_id(z)
            if uid is None or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): err(400,'invalid user_ids')
            if uid not in ids: ids.append(uid)
    with tx(c):
        if 'name' in x and x['name'] is not None: c.execute('UPDATE groups SET name=? WHERE id=?',(x['name'],g['id']))
        if 'user_ids' in x:
            c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
            for uid in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(g['id'],uid))
    g=c.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone(); out=group_obj(c,g); c.close()
    return web.json_response({'group':out})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    c=db(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
    if not w: err(404,'not found')
    g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not g: c.close(); return web.json_response({'deleted':True})
    if g['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: err(403,'forbidden')
    with tx(c):
        c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); c.execute('DELETE FROM groups WHERE id=?',(g['id'],))
    c.close(); return web.json_response({'deleted':True})

from aiohttp import web
from core import db, tx, fail, parse_body, now, as_id, user_by_id

routes = web.RouteTableDef()

@routes.post('/api/dms')
async def create_dm(req):
    b = await parse_body(req)
    if 'user_id' not in b:
        fail(400, 'user_id required')
    other = as_id(b.get('user_id'))
    if other is None:
        fail(400, 'invalid user_id')
    uid = int(req['user']['id'])
    if other == uid:
        fail(400, 'cannot DM self')
    if not user_by_id(other):
        fail(404, 'user not found')
    low, high = sorted((uid, other))
    name = f'dm:{low}:{high}'
    with tx() as c:
        found = c.execute(
            'SELECT id FROM channels WHERE is_dm=1 AND name=?', (name,)
        ).fetchone()
        if found:
            cid = int(found['id'])
        else:
            shared = c.execute(
                'SELECT MIN(w.id) AS wid FROM workspaces w '
                'JOIN members a ON a.workspace_id=w.id AND a.user_id=? '
                'JOIN members b ON b.workspace_id=w.id AND b.user_id=?',
                (uid, other)
            ).fetchone()
            wid = int(shared['wid']) if shared['wid'] is not None else 0
            t = now()
            cid = c.execute(
                'INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) '
                'VALUES(?,?,?,?,?,?,?,?)',
                (wid, name, 1, 1, '', 0, uid, t)
            ).lastrowid
            c.execute(
                'INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',
                (cid, uid, t)
            )
            c.execute(
                'INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',
                (cid, other, t)
            )
    return web.json_response({'channel_id': int(cid)})


import os, re
from aiohttp import web
from core import db, tx, fail, now, file_obj, get_channel, can_access

FILE_DIR='/app/data/files'
def file_allowed(uid, r):
    if int(r['uploader_id']) == int(uid): return True
    if r['message_id'] is None: return False
    mr=db().execute('SELECT channel_id FROM messages WHERE id=? AND deleted=0',(r['message_id'],)).fetchone()
    return bool(mr and can_access(uid,mr['channel_id']))

@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'):
        fail(400,'multipart required')
    try:
        form=await req.post()
    except Exception:
        fail(400,'invalid multipart')
    part=form.get('file')
    if not isinstance(part, web.FileField) or not part.filename:
        fail(400,'file required')
    data=part.file.read()
    if len(data)>10485760:
        fail(413,'file too large')
    ct=part.content_type or 'application/octet-stream'
    os.makedirs(FILE_DIR,exist_ok=True)
    with tx() as c:
        t=now()
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?)',
                      (req['user']['id'],part.filename,ct,len(data),None,None,t))
        fid=cur.lastrowid
        with open(os.path.join(FILE_DIR,str(fid)),'wb') as f:f.write(data)
        r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    return web.json_response({'file':file_obj(r)},status=201)

@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    fid=int(req.match_info['id'])
    r=db().execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    if not r: fail(404,'file not found')
    if not file_allowed(req['user']['id'],r): fail(403,'forbidden')
    return web.json_response({'file':file_obj(r)})

def safe_filename(name):
    return ''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in name)

@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    fid=int(req.match_info['id'])
    r=db().execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    if not r: fail(404,'file not found')
    if not file_allowed(req['user']['id'],r): fail(403,'forbidden')
    path=os.path.join(FILE_DIR,str(fid))
    try:data=open(path,'rb').read()
    except OSError: fail(404,'file not found')
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+safe_filename(r['filename'])+'"'})

import re
from core import ws_obj, role_of, user_obj

def get_ws_local(slug):
    r=db().execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r

def group_obj(r):
    ids=[int(x['user_id']) for x in db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],)).fetchall()]
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':ids}

def validate_group_body(b, wid, create=False):
    if create:
        h=b.get('handle')
        if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): fail(400,'invalid handle')
    name=b.get('name')
    if name is not None and (not isinstance(name,str) or not name.strip() or len(name)>80): fail(400,'invalid name')
    ids=b.get('user_ids')
    if ids is not None:
        if not isinstance(ids,list): fail(400,'invalid user_ids')
        seen=set()
        for x in ids:
            n=as_id(x)
            if n is None or not db().execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,n)).fetchone(): fail(400,'invalid user_ids')
            seen.add(n)
    return name,ids

@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    w=get_ws_local(req.match_info['slug'])
    if not role_of(req['user']['id'],w['id']): fail(403,'forbidden')
    rows=db().execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    return web.json_response({'groups':[group_obj(r) for r in rows]})

@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    w=get_ws_local(req.match_info['slug'])
    if not role_of(req['user']['id'],w['id']): fail(403,'forbidden')
    b=await parse_body(req); name,ids=validate_group_body(b,w['id'],True)
    h=b['handle']; name=name if name is not None else h; ids=[] if ids is None else list(dict.fromkeys(as_id(x) for x in ids))
    if db().execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone(): fail(409,'group exists')
    with tx() as c:
        gid=c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],now())).lastrowid
        for x in ids:c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,x))
        r=c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone()
    return web.json_response({'group':group_obj(r)},status=201)

@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    w=get_ws_local(req.match_info['slug']); h=req.match_info['handle']
    r=db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone()
    if not r: fail(404,'group not found')
    if r['created_by']!=req['user']['id'] and role_of(req['user']['id'],w['id'])!='owner': fail(403,'forbidden')
    b=await parse_body(req); name,ids=validate_group_body(b,w['id'])
    with tx() as c:
        if 'name' in b:c.execute('UPDATE groups SET name=? WHERE id=?',(name,r['id']))
        if 'user_ids' in b:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for x in list(dict.fromkeys(as_id(y) for y in ids or [])):c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],x))
        r=c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone()
    return web.json_response({'group':group_obj(r)})

@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    w=get_ws_local(req.match_info['slug']); h=req.match_info['handle']
    r=db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone()
    if not r:return web.json_response({'deleted':True})
    if r['created_by']!=req['user']['id'] and role_of(req['user']['id'],w['id'])!='owner': fail(403,'forbidden')
    with tx() as c:
        c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
        c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    return web.json_response({'deleted':True})

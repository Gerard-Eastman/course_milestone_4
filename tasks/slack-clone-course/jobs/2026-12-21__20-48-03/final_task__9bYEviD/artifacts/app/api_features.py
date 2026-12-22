from aiohttp import web
from core import *
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(req):
    c=req.app['db']; b=await parse_body(req); uid=as_id(b.get('user_id'))
    if uid is None or uid==req['user']['id']: fail(400,'invalid user_id')
    other=user_by_id(c,uid)
    if not other: fail(404,'user not found')
    a,bid=sorted((req['user']['id'],uid)); name=f'dm:{a}:{bid}'
    old=c.execute('SELECT * FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
    if old: return web.json_response({'channel_id':int(old['id'])})
    shared=c.execute('SELECT MIN(m1.workspace_id) AS wid FROM members m1 JOIN members m2 ON m2.workspace_id=m1.workspace_id WHERE m1.user_id=? AND m2.user_id=?',(req['user']['id'],uid)).fetchone()['wid']
    wid=int(shared) if shared is not None else 0; t=now()
    with tx(c):
        c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,req['user']['id'],t))
        cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],t))
        c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
    return web.json_response({'channel_id':int(cid)})
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    r=user_by_id(req.app['db'],int(req.match_info['id']))
    if not r: fail(404,'user not found')
    return web.json_response({'user':user_obj(r)})
@routes.patch('/api/users/me')
async def patch_me(req):
    c=req.app['db']; b=await parse_body(req)
    limits={'display_name':80,'status_text':100,'status_emoji':64,'avatar_url':500,'timezone':64}
    vals={}
    for k in limits:
        if k in b:
            v=b[k]
            if not isinstance(v,str): fail(400,'invalid profile')
            if len(v)>limits[k] or (k=='display_name' and (not v.strip() or len(v)<1)): fail(400,'invalid profile')
            vals[k]=v
    if 'timezone' in vals:
        try: zoneinfo.ZoneInfo(vals['timezone'])
        except Exception: fail(400,'invalid timezone')
    with tx(c):
        for k,v in vals.items(): c.execute(f'UPDATE users SET {k}=? WHERE id=?',(v,req['user']['id']))
        u=user_by_id(c,req['user']['id'])
        emit_global(c,{'type':'user.updated','user':user_obj(u)})
    return web.json_response({'user':user_obj(user_by_id(c,req['user']['id']))})

import os, re, zoneinfo
@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/'): fail(400,'multipart required')
    try:
        reader=await req.multipart()
        part=await reader.next()
        if part is None or part.name!='file' or not part.filename: fail(400,'file required')
        data=await part.read(decode=False)
        class LocalField:
            pass
        f=LocalField(); f.filename=part.filename; f.content_type=part.headers.get('Content-Type','application/octet-stream'); f.file=None
    except Failure:
        raise
    except Exception as e:
        if req.content_length and req.content_length > 10*1024*1024:
            fail(413,'file too large')
        fail(400,'invalid multipart')
    if len(data)>10485760: fail(413,'file too large')
    c=req.app['db']; t=now(); ct=f.content_type or 'application/octet-stream'
    with tx(c):
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?,?)',(req['user']['id'],f.filename,ct,len(data),data,None,None,t))
        fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
    os.makedirs('/app/data/files',exist_ok=True)
    open('/app/data/files/'+str(fid),'wb').write(data)
    return web.json_response({'file':file_obj(c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone())},status=201)
def allowed_file(c,r,uid):
    if r['uploader_id']==uid: return True
    if r['message_id'] is None: return False
    m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(r['message_id'],)).fetchone()
    return bool(m and can_access(c,uid,get_channel(c,m['channel_id'])))
async def file_row(req):
    c=req.app['db']; fid=as_id(req.match_info['id']); r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    if not r: fail(404,'file not found')
    if not allowed_file(c,r,req['user']['id']): fail(403,'forbidden')
    return c,r
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    c,r=await file_row(req); return web.json_response({'file':file_obj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download(req):
    c,r=await file_row(req); name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    data=r['data']
    if data is None:
        try: data=open('/app/data/files/'+str(r['id']),'rb').read()
        except Exception: data=b''
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
import re
def group_obj(c,r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x['user_id']) for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],)).fetchall()]}
def valid_group_users(c,wid,ids):
    if ids is None: return []
    if not isinstance(ids,list): fail(400,'invalid user_ids')
    out=[]
    for x in ids:
        if isinstance(x,dict): x=x.get('id')
        uid=as_id(x)
        if uid is None or uid in out: fail(400,'invalid user_ids')
        out.append(uid)
    return out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug'])
    if not role_of(c,w['id'],req['user']['id']): fail(403,'forbidden')
    return web.json_response({'groups':[group_obj(c,r) for r in c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug'])
    if not role_of(c,w['id'],req['user']['id']): fail(403,'forbidden')
    b=await parse_body(req); h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): fail(400,'invalid handle')
    name=b.get('name') or h
    if not isinstance(name,str) or not name.strip() or len(name)>80: fail(400,'invalid name')
    ids=valid_group_users(c,w['id'],b.get('user_ids'))
    try:
        with tx(c):
            c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],now()))
            gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            for uid in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,uid))
    except Exception as e:
        if 'UNIQUE' in str(e): fail(409,'group exists')
        raise
    return web.json_response({'group':group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone())},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r: fail(404,'group not found')
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    b=await parse_body(req)
    if 'name' in b and b['name'] is not None and (not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80): fail(400,'invalid name')
    ids=valid_group_users(c,w['id'],b['user_ids']) if 'user_ids' in b and b['user_ids'] is not None else None
    with tx(c):
        if 'name' in b and b['name'] is not None: c.execute('UPDATE groups SET name=? WHERE id=?',(b['name'],r['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for uid in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],uid))
    return web.json_response({'group':group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    c=req.app['db']; w=get_ws(c,req.match_info['slug']); r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r: return web.json_response({'deleted':True})
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: fail(403,'forbidden')
    with tx(c):
        c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],)); c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    return web.json_response({'deleted':True})

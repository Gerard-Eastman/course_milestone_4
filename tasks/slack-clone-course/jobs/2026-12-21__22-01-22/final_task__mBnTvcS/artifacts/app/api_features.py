from aiohttp import web
from core import db,tx,parse_body,now,as_id,ApiError,file_obj
routes=web.RouteTableDef()

@routes.post('/api/dms')
async def create_dm(request):
    b=await parse_body(request)
    raw=b.get('user_id')
    uid=as_id(raw)
    if uid is None or uid==request['user']['id']: raise ApiError(400,'invalid user_id')
    c=db()
    target=c.execute('SELECT id FROM users WHERE id=?',(uid,)).fetchone()
    if not target: raise ApiError(404,'user not found')
    low,high=sorted((int(request['user']['id']),uid))
    name=f'dm:{low}:{high}'
    old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
    if old:
        cid=int(old['id']); c.close()
        return web.json_response({'channel_id':cid})
    shared=c.execute('SELECT MIN(m1.workspace_id) wid FROM members m1 JOIN members m2 ON m2.workspace_id=m1.workspace_id WHERE m1.user_id=? AND m2.user_id=?',(request['user']['id'],uid)).fetchone()
    wid=int(shared['wid']) if shared['wid'] is not None else 0
    t=now()
    with tx(c):
        cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,request['user']['id'],t))
        cid=cur.lastrowid
        c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,request['user']['id'],t))
        c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
    c.close()
    return web.json_response({'channel_id':int(cid)})


import os, re
from aiohttp import web

@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.startswith('multipart/form-data'):
        raise ApiError(400,'multipart required')
    try: form=await request.post()
    except Exception: raise ApiError(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField) or not f.filename: raise ApiError(400,'file required')
    data=f.file.read()
    if len(data)>10485760: raise ApiError(413,'file too large')
    os.makedirs('/app/data/files',exist_ok=True)
    c=db(); t=now()
    with tx(c):
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?)',(request['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),None,None,t))
        fid=cur.lastrowid
        with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
    r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); obj=file_obj(r); c.close()
    return web.json_response({'file':obj},status=201)

@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
    c=db(); r=c.execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r: raise ApiError(404,'file not found')
    if not can_read_file(c,r,request['user']['id']): raise ApiError(403,'forbidden')
    obj=file_obj(r); c.close(); return web.json_response({'file':obj})

@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(request):
    c=db(); r=c.execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r: raise ApiError(404,'file not found')
    if not can_read_file(c,r,request['user']['id']): raise ApiError(403,'forbidden')
    c.close()
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})

import re
from core import ws_obj,role_of,user_obj,user_by_id,emit_global,can_read_file

def get_workspace(c,slug):
    r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not r: raise ApiError(404,'workspace not found')
    return r

def group_obj(c,r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x['user_id']) for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]}

def validate_group(c,w,b,partial=False):
    ids=None
    if 'user_ids' in b and b['user_ids'] is not None:
        if not isinstance(b['user_ids'],list): raise ApiError(400,'invalid user_ids')
        ids=[]
        for x in b['user_ids']:
            uid=as_id(x)
            if uid is None or uid in ids or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): 
                if uid is None or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): raise ApiError(400,'invalid user_ids')
            if uid not in ids: ids.append(uid)
    return ids

@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    c=db(); w=get_workspace(c,request.match_info['slug'])
    if not role_of(c,request['user']['id'],w['id']): raise ApiError(403,'forbidden')
    out=[group_obj(c,x) for x in c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],))]
    c.close(); return web.json_response({'groups':out})

@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    b=await parse_body(request); c=db(); w=get_workspace(c,request.match_info['slug'])
    if not role_of(c,request['user']['id'],w['id']): raise ApiError(403,'forbidden')
    h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): raise ApiError(400,'invalid handle')
    name=b.get('name')
    if name is None: name=h
    elif not isinstance(name,str) or not name.strip() or len(name)>80: raise ApiError(400,'invalid name')
    ids=validate_group(c,w,b) or []
    try:
        with tx(c):
            cur=c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,request['user']['id'],now()))
            gid=cur.lastrowid
            for uid in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,uid))
        out=group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone()); c.close(); return web.json_response({'group':out},status=201)
    except Exception as e:
        c.close()
        if 'UNIQUE' in str(e): raise ApiError(409,'group exists')
        raise

@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    b=await parse_body(request); c=db(); w=get_workspace(c,request.match_info['slug'])
    r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not r: raise ApiError(404,'group not found')
    if r['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: raise ApiError(403,'forbidden')
    ids=validate_group(c,w,b,True)
    if 'name' in b:
        name=b.get('name')
        if not isinstance(name,str) or not name.strip() or len(name)>80: raise ApiError(400,'invalid name')
        with tx(c): c.execute('UPDATE groups SET name=? WHERE id=?',(name,r['id']))
    if ids is not None:
        with tx(c):
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for uid in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],uid))
    out=group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone()); c.close(); return web.json_response({'group':out})

@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    c=db(); w=get_workspace(c,request.match_info['slug']); r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if r and r['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: raise ApiError(403,'forbidden')
    if r:
        with tx(c): c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    c.close(); return web.json_response({'deleted':True})

from zoneinfo import ZoneInfo

@routes.patch('/api/users/me')
async def patch_me(request):
    b=await parse_body(request)
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    checks={}
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str): raise ApiError(400,'invalid profile field')
            if k=='display_name' and (not v.strip() or len(v)<1 or len(v)>80): raise ApiError(400,'invalid display_name')
            if k=='status_text' and len(v)>100: raise ApiError(400,'invalid status_text')
            if k=='status_emoji' and len(v)>64: raise ApiError(400,'invalid status_emoji')
            if k=='avatar_url' and len(v)>500: raise ApiError(400,'invalid avatar_url')
            if k=='timezone':
                if len(v)<1 or len(v)>64: raise ApiError(400,'invalid timezone')
                try: ZoneInfo(v)
                except Exception: raise ApiError(400,'invalid timezone')
            checks[k]=v
    c=db(); uid=request['user']['id']
    with tx(c):
        if checks:
            c.execute('UPDATE users SET '+','.join(k+'=?' for k in checks)+' WHERE id=?',list(checks.values())+[uid])
        u=user_by_id(c,uid); frame={'type':'user.updated','user':user_obj(u)}; emit_global(c,frame)
    u=user_by_id(c,uid); c.close()
    return web.json_response({'user':user_obj(u)})

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    c=db(); u=user_by_id(c,int(request.match_info['id']))
    if not u: raise ApiError(404,'user not found')
    out=user_obj(u); c.close(); return web.json_response({'user':out})

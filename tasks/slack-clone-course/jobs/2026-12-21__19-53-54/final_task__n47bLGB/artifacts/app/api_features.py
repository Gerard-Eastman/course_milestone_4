from aiohttp import web
from core import *
from api_workspaces import get_ws
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(request):
    b=await parse_body(request); uid=as_id(b.get('user_id'))
    if uid is None or uid==request['user']['id']:fail(400,'invalid user_id')
    other=user_by_id(uid)
    if not other:fail(404,'user not found')
    me=request['user']['id']; lo,hi=sorted((me,uid)); name=f'dm:{lo}:{hi}'
    old=db().execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
    if old:return web.json_response({'channel_id':old['id']})
    shared=db().execute('SELECT MIN(m.workspace_id) wid FROM members m JOIN members n ON n.workspace_id=m.workspace_id WHERE m.user_id=? AND n.user_id=?',(me,uid)).fetchone()
    wid=shared['wid'] or 0
    with tx() as c:
        old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if old:cid=old['id']
        else:
            t=now();cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,me,t));cid=cur.lastrowid
            c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,me,t))
            c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
    return web.json_response({'channel_id':cid})
from zoneinfo import ZoneInfo
@routes.patch('/api/users/me')
async def patch_me(request):
    b=await parse_body(request)
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    for k in allowed:
        if k in b and not isinstance(b[k],str): fail(400,'invalid profile')
    if 'display_name' in b and (not b['display_name'].strip() or len(b['display_name'])>80):fail(400,'invalid display_name')
    if 'status_text' in b and len(b['status_text'])>100:fail(400,'invalid status_text')
    if 'status_emoji' in b and len(b['status_emoji'])>64:fail(400,'invalid status_emoji')
    if 'avatar_url' in b and len(b['avatar_url'])>500:fail(400,'invalid avatar_url')
    if 'timezone' in b and (len(b['timezone'])<1 or len(b['timezone'])>64):
        fail(400,'invalid timezone')
    if 'timezone' in b:
        try: ZoneInfo(b['timezone'])
        except Exception: fail(400,'invalid timezone')
    uid=request['user']['id']
    with tx() as c:
        sets=[];args=[]
        for k in allowed:
            if k in b:sets.append(k+'=?');args.append(b[k])
        if sets:c.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',args+[uid])
        u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        emit_global(c,{'type':'user.updated','user':user_obj(u)})
    return web.json_response({'user':user_obj(db().execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())})
import os
from aiohttp import web
@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.startswith('multipart/form-data'):fail(400,'multipart required')
    try: form=await request.post()
    except Exception: fail(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField):fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760:fail(413,'file too large')
    t=now()
    with tx() as c:
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created_at,message_id,pos) VALUES(?,?,?,?,?,?,NULL,NULL)',(request['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),data,t))
        fid=cur.lastrowid
    os.makedirs('/app/data/files',exist_ok=True)
    open('/app/data/files/'+str(fid),'wb').write(data)
    return web.json_response({'file':file_obj(db().execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone())},status=201)
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
    r=db().execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r:fail(404,'file not found')
    if r['message_id']:
        mr=db().execute('SELECT channel_id FROM messages WHERE id=? AND deleted=0',(r['message_id'],)).fetchone()
        if not mr and r['uploader_id']!=request['user']['id']:fail(403,'forbidden')
        if mr and not can_access(request['user']['id'],mr['channel_id']) and r['uploader_id']!=request['user']['id']:fail(403,'forbidden')
    elif r['uploader_id']!=request['user']['id']:fail(403,'forbidden')
    return web.json_response({'file':file_obj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(request):
    r=db().execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r:fail(404,'file not found')
    if r['message_id']:
        mr=db().execute('SELECT channel_id FROM messages WHERE id=? AND deleted=0',(r['message_id'],)).fetchone()
        if not mr and r['uploader_id']!=request['user']['id']:fail(403,'forbidden')
        if mr and not can_access(request['user']['id'],mr['channel_id']) and r['uploader_id']!=request['user']['id']:fail(403,'forbidden')
    elif r['uploader_id']!=request['user']['id']:fail(403,'forbidden')
    import string
    name=''.join(ch if ch in string.printable and 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    data=r['data']
    if data is None:
        try:data=open('/app/data/files/'+str(r['id']),'rb').read()
        except:data=b''
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
import re
def group_obj(r):
    ids=[x['user_id'] for x in db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}
def group_rows(wid):
    return db().execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(wid,)).fetchall()
def valid_group_users(wid,vals):
    if vals is None:return []
    if not isinstance(vals,list):fail(400,'invalid user_ids')
    out=[]
    for x in vals:
        uid=as_id(x)
        if uid is None or uid in out:fail(400,'invalid user_ids')
        if uid is None:fail(400,'invalid user_ids')
        out.append(uid)
    return out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    w=get_ws(request.match_info['slug'])
    if not role_of(request['user']['id'],w['id']):fail(403,'forbidden')
    return web.json_response({'groups':[group_obj(x) for x in group_rows(w['id'])]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    w=get_ws(request.match_info['slug'])
    if not role_of(request['user']['id'],w['id']):fail(403,'forbidden')
    b=await parse_body(request); h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'):fail(400,'invalid handle')
    name=b.get('name') if 'name' in b and b.get('name') is not None else h
    if not isinstance(name,str) or not name.strip() or len(name)>80:fail(400,'invalid name')
    raw=b.get('user_ids')
    if raw is None: ids=[]
    elif not isinstance(raw,list): fail(400,'invalid user_ids')
    else:
        ids=[]
        for value in raw:
            uid=as_id(value)
            if uid is not None and uid not in ids: ids.append(uid)
    try: uid=int(value)
            except Exception: fail(400,'invalid user_ids')
            if isinstance(value,bool) or uid in ids: fail(400,'invalid user_ids')
            ids.append(uid)
    try:
        with tx() as c:
            t=now();cur=c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,request['user']['id'],t));gid=cur.lastrowid
            for uid in ids:c.execute('INSERT INTO group_members VALUES(?,?)',(gid,uid))
    except Exception as e:
        if 'UNIQUE' in str(e):fail(409,'duplicate handle')
        raise
    return web.json_response({'group':group_obj(db().execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone())},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    w=get_ws(request.match_info['slug']);r=db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not r:fail(404,'group not found')
    if r['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']:fail(403,'forbidden')
    b=await parse_body(request); name=b.get('name',r['name'])
    if 'name' in b and name is not None and (not isinstance(name,str) or not name.strip() or len(name)>80):fail(400,'invalid name')
    ids=valid_group_users(w['id'],b['user_ids']) if 'user_ids' in b and b['user_ids'] is not None else None
    with tx() as c:
        if 'name' in b and name is not None:c.execute('UPDATE groups SET name=? WHERE id=?',(name,r['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for uid in ids:c.execute('INSERT INTO group_members VALUES(?,?)',(r['id'],uid))
    return web.json_response({'group':group_obj(db().execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    w=get_ws(request.match_info['slug']);r=db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not r:return web.json_response({'deleted':True})
    if r['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']:fail(403,'forbidden')
    with tx() as c:
        c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],));c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    return web.json_response({'deleted':True})

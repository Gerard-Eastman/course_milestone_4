from aiohttp import web
import core
routes=web.RouteTableDef()
def err(msg,status=400):
    raise core.APIError(status,msg)
@routes.post('/api/dms')
async def create_dm(request):
    uid=request['user']['id']
    b=await core.parse_body(request)
    target=core.as_id(b.get('user_id'))
    if target is None or target==uid:
        err('invalid user_id')
    target_row=core.db().execute('SELECT id FROM users WHERE id=?',(target,)).fetchone()
    if not target_row:
        err('user not found',404)
    low,high=sorted((int(uid),int(target)))
    name=f'dm:{low}:{high}'
    with core.tx() as c:
        existing=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if existing:
            cid=int(existing['id'])
        else:
            shared=c.execute('''
                SELECT MIN(w.id) AS wid
                FROM workspaces w
                JOIN members a ON a.workspace_id=w.id AND a.user_id=?
                JOIN members b ON b.workspace_id=w.id AND b.user_id=?
            ''',(uid,target)).fetchone()
            wid=int(shared['wid']) if shared['wid'] is not None else 0
            row=c.execute('''INSERT INTO channels
                (workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at)
                VALUES(?,?,?,?,?,?,?,?)''',
                (wid,name,1,1,'',0,uid,core.now()))
            cid=int(row.lastrowid)
            c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,core.now()))
            c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,target,core.now()))
    return web.json_response({'channel_id':cid})

import os, re, mimetypes
from aiohttp import web
@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.startswith('multipart/form-data'):
        err('multipart required')
    try: form=await request.post()
    except Exception: err('invalid multipart')
    part=form.get('file')
    if not isinstance(part,web.FileField) or not part.filename: err('file required')
    data=part.file.read()
    if len(data)>10485760: err('file too large',413)
    ctype=part.content_type or 'application/octet-stream'
    os.makedirs('/app/data/files',exist_ok=True)
    with core.tx() as c:
        row=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?,?)',(request['user']['id'],part.filename,ctype,len(data),data,None,None,core.now()))
        fid=row.lastrowid
        c.execute('UPDATE files SET message_id=NULL,pos=NULL WHERE id=?',(fid,))
        fr=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    open('/app/data/files/'+str(fid),'wb').write(data)
    return web.json_response({'file':core.file_obj(fr)},status=201)
def file_access(uid,fr):
    if fr['uploader_id']==uid: return True
    if fr['message_id'] is None: return False
    r=core.db().execute('SELECT channel_id FROM messages WHERE id=? AND deleted=0',(fr['message_id'],)).fetchone()
    return bool(r and core.can_access(uid,r['channel_id']))
def safe_filename(name):
    return ''.join(ch if 32<=ord(ch)<=126 and ch not in ('"','\\') else '_' for ch in name)
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
    fr=core.db().execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not fr: err('file not found',404)
    if not file_access(request['user']['id'],fr): err('forbidden',403)
    return web.json_response({'file':core.file_obj(fr)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(request):
    fr=core.db().execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not fr: err('file not found',404)
    if not file_access(request['user']['id'],fr): err('forbidden',403)
    return web.Response(body=bytes(fr['data']),headers={'Content-Type':fr['content_type'],'Content-Disposition':'attachment; filename="'+safe_filename(fr['filename'])+'"'})

import re
def group_obj(r):
    ids=[int(x['user_id']) for x in core.db().execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],)).fetchall()]
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':ids}
def group_checks(b,wid,partial=False):
    if 'name' in b and b['name'] is not None and (not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80): err('invalid name')
    if 'user_ids' in b and b['user_ids'] is not None:
        xs=b['user_ids']
        if not isinstance(xs,list): err('invalid user_ids')
        for x in xs:
            x=core.as_id(x)
            if x is None or core.role_of(int(x),wid) is None: err('invalid user_ids')
    return
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    w=core.get_ws(request.match_info['slug'])
    if not core.role_of(request['user']['id'],w['id']): err('forbidden',403)
    rows=core.db().execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    return web.json_response({'groups':[group_obj(x) for x in rows]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    w=core.get_ws(request.match_info['slug']); uid=request['user']['id']
    if not core.role_of(uid,w['id']): err('forbidden',403)
    b=await core.parse_body(request); h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): err('invalid handle')
    group_checks(b,w['id']); name=b.get('name') or h; ids=[]
    for raw in (b.get('user_ids') or []):
        x=core.as_id(raw)
        if x not in ids: ids.append(x)
    try:
        with core.tx() as c:
            x=c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,uid,core.now()))
            gid=x.lastrowid
            for i in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,core.as_id(i)))
            r=c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone()
    except Exception as e:
        if 'UNIQUE' in str(e): err('duplicate handle',409)
        raise
    return web.json_response({'group':group_obj(r)},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    w=core.get_ws(request.match_info['slug'])
    r=core.db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not r: err('group not found',404)
    if request['user']['id'] not in (r['created_by'],w['owner_id']): err('forbidden',403)
    b=await core.parse_body(request); group_checks(b,w['id'])
    with core.tx() as c:
        if 'name' in b and b['name'] is not None: c.execute('UPDATE groups SET name=? WHERE id=?',(b['name'],r['id']))
        if 'user_ids' in b and b['user_ids'] is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            seen=[]
            for i in b['user_ids']:
                x=core.as_id(i)
                if x not in seen: seen.append(x)
            for i in seen: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],i))
        r=c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone()
    return web.json_response({'group':group_obj(r)})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    w=core.get_ws(request.match_info['slug'])
    r=core.db().execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if r and request['user']['id'] not in (r['created_by'],w['owner_id']): err('forbidden',403)
    if r:
        with core.tx() as c:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],)); c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    return web.json_response({'deleted':True})

from zoneinfo import ZoneInfo
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    u=core.db().execute('SELECT * FROM users WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not u: err('user not found',404)
    return web.json_response({'user':core.user_obj(u)})
@routes.patch('/api/users/me')
async def patch_me(request):
    uid=request['user']['id']; b=await core.parse_body(request)
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    for k in allowed:
        if k in b and not isinstance(b[k],str): err('invalid '+k)
    if 'display_name' in b and (not b['display_name'].strip() or len(b['display_name'])>80): err('invalid display_name')
    if 'timezone' in b:
        if not 1<=len(b['timezone'])<=64: err('invalid timezone')
        try: ZoneInfo(b['timezone'])
        except Exception: err('invalid timezone')
    if 'avatar_url' in b and len(b['avatar_url'])>500: err('invalid avatar_url')
    if 'status_text' in b and len(b['status_text'])>100: err('invalid status_text')
    if 'status_emoji' in b and len(b['status_emoji'])>64: err('invalid status_emoji')
    with core.tx() as c:
        vals={k:b[k] for k in allowed if k in b}
        if vals:
            c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(uid,))
        u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        core.emit_global(c,{'type':'user.updated','user':core.user_obj(u)})
    return web.json_response({'user':core.user_obj(u)})

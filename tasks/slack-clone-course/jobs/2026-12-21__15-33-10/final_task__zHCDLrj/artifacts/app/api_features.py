from aiohttp import web
import core
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(req):
    b=core.parse_body(await req.read())
    raw=b.get('user_id')
    uid=core.as_id(raw)
    if uid is None or uid==req['user']['id']: core.fail(400,'invalid user_id')
    c=core.db()
    if not c.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): core.fail(404,'user not found')
    low,high=sorted((req['user']['id'],uid)); name=f'dm:{low}:{high}'
    old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
    if old: return web.json_response({'channel_id':int(old['id'])})
    shared=c.execute('SELECT MIN(w.id) id FROM workspaces w JOIN members a ON a.workspace_id=w.id AND a.user_id=? JOIN members b ON b.workspace_id=w.id AND b.user_id=?',(req['user']['id'],uid)).fetchone()
    wid=int(shared['id'] or 0)
    with core.tx() as x:
        old=x.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
        if old: cid=old['id']
        else:
            cur=x.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,req['user']['id'],core.now()))
            cid=cur.lastrowid
            t=core.now()
            x.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,req['user']['id'],t))
            x.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
    return web.json_response({'channel_id':int(cid)})
import os, re
@routes.post('/api/files')
async def upload_file(req):
    if 'multipart/form-data' not in req.content_type: core.fail(400,'multipart required')
    try: form=await req.post()
    except Exception: core.fail(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField): core.fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: core.fail(413,'file too large')
    os.makedirs('/app/data/files',exist_ok=True)
    t=core.now()
    with core.tx() as c:
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?,?)',(req['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),data,None,None,t))
        fid=cur.lastrowid
        with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
        row=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    return web.json_response({'file':core.file_obj(row)},status=201)
def file_access(c,row,uid):
    if row['uploader_id']==uid:return True
    for x in c.execute('SELECT m.channel_id FROM messages m WHERE m.id=? AND m.deleted=0',(row['message_id'],)):
        return core.can_access(c,c.execute('SELECT * FROM channels WHERE id=?',(x['channel_id'],)).fetchone(),uid)
    return False
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    c=core.db(); row=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not row: core.fail(404,'file not found')
    if not file_access(c,row,req['user']['id']): core.fail(403,'forbidden')
    return web.json_response({'file':core.file_obj(row)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    c=core.db(); row=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not row: core.fail(404,'file not found')
    if not file_access(c,row,req['user']['id']): core.fail(403,'forbidden')
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in row['filename'])
    path='/app/data/files/'+str(row['id'])
    data=open(path,'rb').read() if os.path.exists(path) else row['data']
    return web.Response(body=data,headers={'Content-Type':row['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
import re
def group_obj(c,r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],))]}
def group_ws(c,slug,uid):
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w: core.fail(404,'workspace not found')
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): core.fail(403,'forbidden')
    return w
def group_users(c,wid,vals):
    if vals is None:return []
    if not isinstance(vals,list): core.fail(400,'invalid user_ids')
    out=[]
    for v in vals:
        i=core.as_id(v)
        if i is None: core.fail(400,'invalid user_ids')
        if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,i)).fetchone(): core.fail(400,'invalid user_ids')
        if i not in out: out.append(i)
    return out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    c=core.db(); w=group_ws(c,req.match_info['slug'],req['user']['id'])
    return web.json_response({'groups':[group_obj(c,r) for r in c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],))]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    c=core.db(); w=group_ws(c,req.match_info['slug'],req['user']['id']); b=core.parse_body(await req.read())
    h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): core.fail(400,'invalid handle')
    name=b.get('name',h)
    if name is None:name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80: core.fail(400,'invalid name')
    ids=group_users(c,w['id'],b.get('user_ids'))
    try:
        with core.tx() as z:
            cur=z.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],core.now())); gid=cur.lastrowid
            for i in ids:z.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,i))
            r=z.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone()
    except __import__('sqlite3').IntegrityError: core.fail(409,'duplicate handle')
    return web.json_response({'group':group_obj(c,r)},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    c=core.db(); w=group_ws(c,req.match_info['slug'],req['user']['id']); r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r: core.fail(404,'group not found')
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
    b=core.parse_body(await req.read()); name=b.get('name',r['name'])
    if name is None:name=r['handle']
    if not isinstance(name,str) or not name.strip() or len(name)>80: core.fail(400,'invalid name')
    ids=group_users(c,w['id'],b['user_ids']) if 'user_ids' in b and b['user_ids'] is not None else None
    with core.tx() as z:
        z.execute('UPDATE groups SET name=? WHERE id=?',(name,r['id']))
        if ids is not None:
            z.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for i in ids:z.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],i))
        r=z.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone()
    return web.json_response({'group':group_obj(c,r)})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    c=core.db(); w=group_ws(c,req.match_info['slug'],req['user']['id']); r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if r and r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: core.fail(403,'forbidden')
    if r:
        with core.tx() as z:
            z.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],)); z.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    return web.json_response({'deleted':True})
from zoneinfo import ZoneInfo
@routes.get('/api/users/{id:[0-9]+}')
async def get_user(req):
    u=core.user_by_id(core.db(),int(req.match_info['id']))
    return web.json_response({'user':core.user_obj(u)})
@routes.patch('/api/users/me')
async def patch_me(req):
    b=core.parse_body(await req.read())
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    for k in allowed:
        if k in b and not isinstance(b[k],str): core.fail(400,'invalid profile')
    if 'display_name' in b and (not b['display_name'].strip() or len(b['display_name'])>80): core.fail(400,'invalid display_name')
    if 'status_text' in b and len(b['status_text'])>100: core.fail(400,'invalid status_text')
    if 'status_emoji' in b and len(b['status_emoji'])>64: core.fail(400,'invalid status_emoji')
    if 'avatar_url' in b and len(b['avatar_url'])>500: core.fail(400,'invalid avatar_url')
    if 'timezone' in b and (len(b['timezone'])<1 or len(b['timezone'])>64):
        core.fail(400,'invalid timezone')
    if 'timezone' in b:
        try: ZoneInfo(b['timezone'])
        except Exception: core.fail(400,'invalid timezone')
    uid=req['user']['id']
    with core.tx() as c:
        if b:
            keys=[k for k in allowed if k in b]
            if keys:
                q='UPDATE users SET '+','.join(k+'=?' for k in keys)+' WHERE id=?'
                c.execute(q,[b[k] for k in keys]+[uid])
        u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        core.emit_global(c,{'type':'user.updated','user':core.user_obj(u)})
    return web.json_response({'user':core.user_obj(u)})

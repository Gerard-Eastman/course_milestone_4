from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,user_by_id,file_obj,emit_global,user_obj,user_obj,can_read_file
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(req):
    b=await parse_body(req); raw=b.get('user_id'); uid=as_id(raw)
    if uid is None or uid==req['user']['id']: fail(400,'invalid user_id')
    c=db(); target=user_by_id(c,uid); me=req['user']['id']; low,high=sorted((me,uid)); name=f'dm:{low}:{high}'
    old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
    if old:
        cid=old['id']; c.close(); return web.json_response({'channel_id':cid})
    shared=c.execute('SELECT MIN(m1.workspace_id) wid FROM members m1 JOIN members m2 ON m1.workspace_id=m2.workspace_id WHERE m1.user_id=? AND m2.user_id=?',(me,uid)).fetchone()['wid']
    wid=shared if shared is not None else 0
    try:
        with tx(c):
            t=now()
            row=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,me,t))
            cid=row.lastrowid
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,me,t))
            c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,t))
    except Exception as e:
        if 'UNIQUE' in str(e):
            row=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone(); cid=row['id']
        else: raise
    c.close(); return web.json_response({'channel_id':cid})

@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'):
        fail(400,'multipart required')
    try:
        form=await req.post()
    except Exception:
        fail(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField): fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: fail(413,'file too large')
    import os
    os.makedirs('/app/data/files',exist_ok=True)
    c=db(); t=now()
    try:
        with tx(c):
            r=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?)',(req['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),None,None,t))
            fid=r.lastrowid
            with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
        row=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
        c.close(); return web.json_response({'file':file_obj(row)},status=201)
    except Exception:
        c.close()
        try: os.unlink('/app/data/files/'+str(fid))
        except Exception: pass
        raise
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    c=db(); r=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: c.close(); fail(404,'unknown file')
    if not can_read_file(c,r,req['user']['id']): c.close(); fail(403,'forbidden')
    out={'file':file_obj(r)}; c.close(); return web.json_response(out)
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    c=db(); r=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r: c.close(); fail(404,'unknown file')
    if not can_read_file(c,r,req['user']['id']): c.close(); fail(403,'forbidden')
    c.close()
    import re
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    try: data=open('/app/data/files/'+str(r['id']),'rb').read()
    except FileNotFoundError: fail(404,'unknown file')
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
import re
from core import db,tx,fail,parse_body,now,as_id,get_ws,role_of
def group_obj(c,r):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],)).fetchall()]}
def group_access(c,w,uid):
    if not role_of(c,w['id'],uid): fail(403,'forbidden')
def group_users(c,wid,vals):
    if vals is None: return []
    if not isinstance(vals,list): fail(400,'invalid users')
    out=[]
    for v in vals:
        x=as_id(v)
        if x is None or x in out or not c.execute('SELECT 1 FROM users WHERE id=? AND (EXISTS (SELECT 1 FROM members WHERE workspace_id=? AND user_id=users.id) OR EXISTS (SELECT 1 FROM channel_members cm JOIN channels ch ON ch.id=cm.channel_id WHERE ch.workspace_id=? AND cm.user_id=users.id))',(x,wid,wid)).fetchone(): fail(400,'invalid users')
        out.append(x)
    return out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    c=db(); w=get_ws(c,req.match_info['slug']); group_access(c,w,req['user']['id'])
    out=[group_obj(c,r) for r in c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()]; c.close(); return web.json_response({'groups':out})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    c=db(); w=get_ws(c,req.match_info['slug']); group_access(c,w,req['user']['id']); b=await parse_body(req); h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'): c.close(); fail(400,'invalid handle')
    name=h if b.get('name') is None else b['name']
    if not isinstance(name,str) or not name.strip() or len(name)>80: c.close(); fail(400,'invalid name')
    ids=group_users(c,w['id'],b.get('user_ids'))
    try:
        with tx(c):
            gid=c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],now())).lastrowid
            for x in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,x))
    except Exception as e:
        if 'UNIQUE' in str(e): c.close(); fail(409,'group exists')
        raise
    out=group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone()); c.close(); return web.json_response({'group':out},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    c=db(); w=get_ws(c,req.match_info['slug']); r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r: c.close(); fail(404,'unknown group')
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    b=await parse_body(req)
    if 'name' in b and b['name'] is not None and (not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80): c.close(); fail(400,'invalid name')
    ids=group_users(c,w['id'],b['user_ids']) if 'user_ids' in b and b['user_ids'] is not None else None
    with tx(c):
        if 'name' in b and b['name'] is not None: c.execute('UPDATE groups SET name=? WHERE id=?',(b['name'],r['id']))
        if ids is not None:
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],))
            for x in ids: c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(r['id'],x))
    out=group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(r['id'],)).fetchone()); c.close(); return web.json_response({'group':out})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    c=db(); w=get_ws(c,req.match_info['slug']); r=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if r and r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']: c.close(); fail(403,'forbidden')
    if r:
        with tx(c):
            c.execute('DELETE FROM group_members WHERE group_id=?',(r['id'],)); c.execute('DELETE FROM groups WHERE id=?',(r['id'],))
    c.close(); return web.json_response({'deleted':True})
from zoneinfo import ZoneInfo
@routes.patch('/api/users/me')
async def patch_me(req):
    c=db(); uid=req['user']['id']; b=await parse_body(req)
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    vals={}
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str): c.close(); fail(400,'invalid profile')
            if k=='display_name' and (not v.strip() or len(v)<1 or len(v)>80): c.close(); fail(400,'invalid display_name')
            if k=='status_text' and len(v)>100: c.close(); fail(400,'invalid status_text')
            if k=='status_emoji' and len(v)>64: c.close(); fail(400,'invalid status_emoji')
            if k=='avatar_url' and len(v)>500: c.close(); fail(400,'invalid avatar_url')
            if k=='timezone':
                if len(v)<1 or len(v)>64:
                    c.close(); fail(400,'invalid timezone')
                try: ZoneInfo(v)
                except Exception: c.close(); fail(400,'invalid timezone')
            vals[k]=v
    with tx(c):
        if vals:
            sets=','.join(k+'=?' for k in vals)
            c.execute('UPDATE users SET '+sets+' WHERE id=?',list(vals.values())+[uid])
        r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        emit_global(c,{'type':'user.updated','user':user_obj(r)})
    out=user_obj(r); c.close(); return web.json_response({'user':out})

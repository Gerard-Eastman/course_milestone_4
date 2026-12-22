from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id,channel_obj
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def create_dm(request):
 b=await parse_body(request); uid=as_id(b.get('user_id')); me=request['user']['id']
 if uid is None or uid==me: fail(400,'invalid user_id')
 c=db()
 try:
  if not c.execute('SELECT 1 FROM users WHERE id=?',(uid,)).fetchone(): fail(404,'user not found')
  lo,hi=sorted((me,uid)); name=f'dm:{lo}:{hi}'
  old=c.execute('SELECT id FROM channels WHERE is_dm=1 AND name=?',(name,)).fetchone()
  if old: return web.json_response({'channel_id':int(old['id'])})
  shared=c.execute('SELECT MIN(a.workspace_id) wid FROM members a JOIN members b ON b.workspace_id=a.workspace_id WHERE a.user_id=? AND b.user_id=?',(me,uid)).fetchone()['wid'] or 0
  with tx(c):
   cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(shared,name,1,1,'',0,me,now())).lastrowid
   c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,me,now()))
   c.execute('INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(cid,uid,now()))
  return web.json_response({'channel_id':int(cid)})
 finally:c.close()
import os
from core import file_obj, user_obj, can_read_file
@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.startswith('multipart/form-data'): fail(400,'multipart required')
    try: form=await request.post()
    except Exception: fail(400,'invalid multipart')
    part=form.get('file')
    if not hasattr(part,'filename') or not part.filename: fail(400,'file required')
    data=part.file.read()
    if len(data)>10485760: fail(413,'file too large')
    c=db()
    try:
        ct=part.content_type or 'application/octet-stream'
        with tx(c):
            cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,message_id,pos,created_at) VALUES(?,?,?,?,?,?,?)',(request['user']['id'],part.filename,ct,len(data),None,None,now()))
            fid=cur.lastrowid
            os.makedirs('/app/data/files',exist_ok=True)
            with open('/app/data/files/'+str(fid),'wb') as f: f.write(data)
        return web.json_response({'file':file_obj(c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone())},status=201)
    finally:c.close()
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
    c=db()
    try:
        r=c.execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
        if not r: fail(404,'file not found')
        if not can_read_file(c,r,request['user']['id']): fail(403,'forbidden')
        return web.json_response({'file':file_obj(r)})
    finally:c.close()
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(request):
    c=db()
    try:
        r=c.execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
        if not r: fail(404,'file not found')
        if not can_read_file(c,r,request['user']['id']): fail(403,'forbidden')
        name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
        return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),headers={'Content-Type':r['content_type'],'Content-Disposition':f'attachment; filename="{name}"'})
    finally:c.close()
import re
def group_obj(c,r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x['user_id']) for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(r['id'],)).fetchall()]}
def group_ws(c,slug,u):
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w: fail(404,'workspace not found')
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u)).fetchone(): fail(403,'forbidden')
    return w
def group_validate(c,w,b,create=False):
    h=b.get('handle')
    if create and (not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here')): fail(400,'invalid handle')
    n=b.get('name',None)
    if n is not None and (not isinstance(n,str) or not n.strip() or len(n)>80): fail(400,'invalid name')
    ids=b.get('user_ids',None)
    if ids is not None:
        if not isinstance(ids,list): fail(400,'invalid user_ids')
        seen=[]
        for x in ids:
            i=as_id(x)
            if i is None or not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],i)).fetchone(): fail(400,'invalid user_ids')
            if i not in seen: seen.append(int(i))
        ids=seen
    return h,(h if n is None else n),([] if ids is None else ids)
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    c=db()
    try:
        w=group_ws(c,request.match_info['slug'],request['user']['id'])
        return web.json_response({'groups':[group_obj(c,x) for x in c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()]})
    finally:c.close()
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    b=await parse_body(request); c=db()
    try:
        w=group_ws(c,request.match_info['slug'],request['user']['id']); h,n,ids=group_validate(c,w,b,True)
        with tx(c):
            try: gid=c.execute('INSERT INTO groups(workspace_id,handle,name,created_by,created_at) VALUES(?,?,?,?,?)',(w['id'],h,n,request['user']['id'],now())).lastrowid
            except Exception as e:
                if 'UNIQUE' in str(e): fail(409,'group exists')
                raise
            for i in ids:c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,i))
        return web.json_response({'group':group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone())},status=201)
    finally:c.close()
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    b=await parse_body(request); c=db()
    try:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
        if not w: fail(404,'workspace not found')
        g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
        if not g: fail(404,'group not found')
        if g['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: fail(403,'forbidden')
        _,n,ids=group_validate(c,w,b)
        with tx(c):
            if 'name' in b and b.get('name') is not None:c.execute('UPDATE groups SET name=? WHERE id=?',(n,g['id']))
            if 'user_ids' in b:
                c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
                for i in ids:c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(g['id'],i))
        return web.json_response({'group':group_obj(c,c.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone())})
    finally:c.close()
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    c=db()
    try:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(request.match_info['slug'],)).fetchone()
        if not w: fail(404,'workspace not found')
        g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],request.match_info['handle'])).fetchone()
        if g and g['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: fail(403,'forbidden')
        if g:
            with tx(c): c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); c.execute('DELETE FROM groups WHERE id=?',(g['id'],))
        return web.json_response({'deleted':True})
    finally:c.close()
from zoneinfo import ZoneInfo
@routes.patch('/api/users/me')
async def patch_me(request):
    b=await parse_body(request)
    allowed={'display_name':(1,80),'timezone':(1,64),'avatar_url':(0,500),'status_text':(0,100),'status_emoji':(0,64)}
    for k,(lo,hi) in allowed.items():
        if k in b:
            v=b[k]
            if not isinstance(v,str): fail(400,'invalid profile')
            if len(v)<lo or len(v)>hi or (k=='display_name' and not v.strip()): fail(400,'invalid profile')
            if k=='timezone':
                try: ZoneInfo(v)
                except Exception: fail(400,'invalid timezone')
    c=db()
    try:
        with tx(c):
            for k in allowed:
                if k in b: c.execute(f'UPDATE users SET {k}=? WHERE id=?',(b[k],request['user']['id']))
            r=c.execute('SELECT * FROM users WHERE id=?',(request['user']['id'],)).fetchone()
            from core import emit_global
            emit_global(c,{'type':'user.updated','user':user_obj(r)})
        return web.json_response({'user':user_obj(r)})
    finally:c.close()

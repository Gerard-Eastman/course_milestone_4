from aiohttp import web
from core import db,tx,fail,parse_body,now,as_id
routes=web.RouteTableDef()

@routes.post('/api/dms')
async def create_dm(request):
    b=parse_body(request); target=as_id(b.get('user_id')); uid=request['user']['id']
    if target is None or target==uid: fail(400,'invalid user_id')
    c=db(); user=c.execute('select id from users where id=?',(target,)).fetchone(); c.close()
    if not user: fail(404,'user not found')
    low,high=sorted((uid,target)); name=f'dm:{low}:{high}'
    with tx() as c:
        old=c.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
        if old: cid=old['id']
        else:
            common=c.execute('select min(m1.workspace_id) wid from members m1 join members m2 on m1.workspace_id=m2.workspace_id where m1.user_id=? and m2.user_id=?',(uid,target)).fetchone()['wid']
            wid=common if common is not None else 0
            t=now()
            c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,uid,t))
            cid=c.execute('select last_insert_rowid() id').fetchone()['id']
            c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,uid,t))
            c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,target,t))
    return web.json_response({'channel_id':int(cid)})

import os, re
from aiohttp import web
from core import file_obj,as_id,db,tx,fail,now,can_read_file

@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.lower().startswith('multipart/form-data'): fail(400,'multipart required')
    form=await request.post(); f=form.get('file')
    if not isinstance(f,web.FileField): fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: fail(413,'file too large')
    ct=f.content_type or 'application/octet-stream'; name=f.filename
    os.makedirs('/app/data/files',exist_ok=True)
    with tx() as c:
        t=now(); c.execute('insert into files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) values(?,?,?,?,?,?,?,?)',(request['user']['id'],name,ct,len(data),data,None,None,t))
        fid=c.execute('select last_insert_rowid() id').fetchone()['id']
        open('/app/data/files/'+str(fid),'wb').write(data)
        r=c.execute('select * from files where id=?',(fid,)).fetchone()
    return web.json_response({'file':file_obj(r)},status=201)

def find_file(fid):
    c=db(); r=c.execute('select * from files where id=?',(fid,)).fetchone(); c.close()
    if not r: fail(404,'file not found')
    return r

@routes.get('/api/files/{id}')
async def get_file(request):
    fid=as_id(request.match_info['id'])
    if fid is None: fail(404,'file not found')
    r=find_file(fid)
    if not can_read_file(r,request['user']['id']): fail(403,'forbidden')
    return web.json_response({'file':file_obj(r)})

@routes.get('/api/files/{id}/download')
async def download_file(request):
    fid=as_id(request.match_info['id']); r=find_file(fid)
    if not can_read_file(r,request['user']['id']): fail(403,'forbidden')
    safe=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    path='/app/data/files/'+str(fid)
    data=open(path,'rb').read() if os.path.exists(path) else r['data']
    return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+safe+'"'})

import re
def group_obj(r):
    c=db(); ids=[x['user_id'] for x in c.execute('select user_id from group_members where group_id=? order by rowid',(r['id'],)).fetchall()]; c.close()
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':ids}
def group_ws(slug):
    c=db(); w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); c.close()
    if not w: fail(404,'workspace not found')
    return w
def valid_users(c,wid,vals):
    if vals is None:return []
    if not isinstance(vals,list):fail(400,'invalid user_ids')
    out=[]
    for x in vals:
        i=as_id(x)
        if i is None or not c.execute('select 1 from members where workspace_id=? and user_id=?',(wid,i)).fetchone():fail(400,'invalid user_ids')
        if i not in out:out.append(i)
    return out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    w=group_ws(request.match_info['slug']); uid=request['user']['id']
    if not crole(uid,w['id']):fail(403,'forbidden')
    c=db(); rows=c.execute('select * from groups where workspace_id=? order by id',(w['id'],)).fetchall(); c.close()
    return web.json_response({'groups':[group_obj(x) for x in rows]})
def crole(uid,wid): return dbrole(uid,wid)
def dbrole(uid,wid):
    c=db(); r=c.execute('select role from members where user_id=? and workspace_id=?',(uid,wid)).fetchone(); c.close(); return r
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    w=group_ws(request.match_info['slug']); uid=request['user']['id']
    if not crole(uid,w['id']):fail(403,'forbidden')
    b=parse_body(request); h=b.get('handle'); name=b.get('name')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'):fail(400,'invalid handle')
    if name is None:name=h
    if not isinstance(name,str) or not name.strip() or len(name)>80:fail(400,'invalid name')
    with tx() as c:
        if c.execute('select 1 from groups where workspace_id=? and handle=?',(w['id'],h)).fetchone():fail(409,'group exists')
        ids=valid_users(c,w['id'],b.get('user_ids')); t=now()
        c.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],h,name,uid,t)); gid=c.execute('select last_insert_rowid() id').fetchone()['id']
        for i in ids:c.execute('insert into group_members values(?,?)',(gid,i))
        r=c.execute('select * from groups where id=?',(gid,)).fetchone()
    return web.json_response({'group':group_obj(r)},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    w=group_ws(request.match_info['slug']); uid=request['user']['id']; b=parse_body(request); c=db()
    r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if not r:c.close();fail(404,'group not found')
    if r['created_by']!=uid and w['owner_id']!=uid:c.close();fail(403,'forbidden')
    if 'name' in b and b['name'] is not None and (not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80):c.close();fail(400,'invalid name')
    if 'user_ids' in b: ids=valid_users(c,w['id'],b['user_ids'])
    else: ids=None
    with tx() as x:
        if 'name' in b and b['name'] is not None:x.execute('update groups set name=? where id=?',(b['name'],r['id']))
        if ids is not None:
            x.execute('delete from group_members where group_id=?',(r['id'],))
            for i in ids:x.execute('insert into group_members values(?,?)',(r['id'],i))
        out=x.execute('select * from groups where id=?',(r['id'],)).fetchone()
    c.close(); return web.json_response({'group':group_obj(out)})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    w=group_ws(request.match_info['slug']); uid=request['user']['id']; c=db(); r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
    if r and r['created_by']!=uid and w['owner_id']!=uid:c.close();fail(403,'forbidden')
    if r:
        with tx() as x:x.execute('delete from group_members where group_id=?',(r['id'],));x.execute('delete from groups where id=?',(r['id'],))
    c.close();return web.json_response({'deleted':True})

from zoneinfo import ZoneInfo

@routes.get('/api/users/{id:[0-9]+}')
async def get_user(request):
    uid=as_id(request.match_info['id'])
    c=db(); r=c.execute('select * from users where id=?',(uid,)).fetchone(); c.close()
    if not r: fail(404,'user not found')
    from core import user_obj
    return web.json_response({'user':user_obj(r)})

@routes.patch('/api/users/me')
async def patch_me(request):
    b=parse_body(request); uid=request['user']['id']
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    vals={k:b[k] for k in allowed if k in b}
    for k,v in vals.items():
        if not isinstance(v,str): fail(400,'invalid profile')
    if 'display_name' in vals and (not vals['display_name'].strip() or not 1<=len(vals['display_name'])<=80): fail(400,'invalid display_name')
    if 'status_text' in vals and len(vals['status_text'])>100: fail(400,'invalid status_text')
    if 'status_emoji' in vals and len(vals['status_emoji'])>64: fail(400,'invalid status_emoji')
    if 'avatar_url' in vals and len(vals['avatar_url'])>500: fail(400,'invalid avatar_url')
    if 'timezone' in vals:
        if not 1<=len(vals['timezone'])<=64: fail(400,'invalid timezone')
        try: ZoneInfo(vals['timezone'])
        except Exception: fail(400,'invalid timezone')
    with tx() as c:
        if vals:
            sets=','.join(k+'=?' for k in vals)
            c.execute('update users set '+sets+' where id=?',tuple(vals.values())+(uid,))
        r=c.execute('select * from users where id=?',(uid,)).fetchone()
        from core import user_obj,emit_global
        emit_global(c,{'type':'user.updated','user':user_obj(r)})
    return web.json_response({'user':user_obj(r)})

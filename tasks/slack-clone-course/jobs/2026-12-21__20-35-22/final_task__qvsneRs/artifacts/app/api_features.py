from aiohttp import web
from zoneinfo import ZoneInfo
import os,re
from core import db,tx,fail,parse_body,now,user_obj,emit_global,user_by_id,as_id,file_obj,role_of
routes=web.RouteTableDef()
@routes.patch('/api/users/me')
async def patch_me(request):
    b=parse_body(await request.read())
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    for k in allowed:
        if k in b and not isinstance(b[k],str): fail(400,'invalid profile')
    if 'display_name' in b and (not b['display_name'].strip() or len(b['display_name'])>80): fail(400,'invalid display_name')
    if 'timezone' in b:
        if not 1<=len(b['timezone'])<=64: fail(400,'invalid timezone')
        try: ZoneInfo(b['timezone'])
        except Exception: fail(400,'invalid timezone')
    if 'avatar_url' in b and len(b['avatar_url'])>500: fail(400,'invalid avatar_url')
    if 'status_text' in b and len(b['status_text'])>100: fail(400,'invalid status_text')
    if 'status_emoji' in b and len(b['status_emoji'])>64: fail(400,'invalid status_emoji')
    c=db()
    try:
        uid=request['user']['id']
        with tx(c):
            fields=[]; vals=[]
            for k in allowed:
                if k in b: fields.append(k+'=?'); vals.append(b[k])
            if fields:
                c.execute('update users set '+','.join(fields)+' where id=?',vals+[uid])
            r=c.execute('select * from users where id=?',(uid,)).fetchone()
            emit_global(c,{'type':'user.updated','user':user_obj(r)})
        return web.json_response({'user':user_obj(r)})
    finally:c.close()

@routes.post('/api/dms')
async def create_dm(request):
    b=parse_body(await request.read())
    uid=as_id(b.get('user_id'))
    if uid is None: fail(400,'invalid user_id')
    if uid==request['user']['id']: fail(400,'cannot DM self')
    c=db()
    try:
        other=user_by_id(c,uid)
        if not other: fail(404,'user not found')
        lo,hi=sorted((request['user']['id'],uid)); name=f'dm:{lo}:{hi}'
        with tx(c):
            old=c.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
            if old: cid=old['id']
            else:
                shared=c.execute('select min(m1.workspace_id) wid from members m1 join members m2 on m1.workspace_id=m2.workspace_id where m1.user_id=? and m2.user_id=?',(request['user']['id'],uid)).fetchone()['wid']
                wid=shared if shared is not None else 0
                t=now()
                c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,request['user']['id'],t))
                cid=c.execute('select last_insert_rowid()').fetchone()[0]
                c.execute('insert or ignore into channel_members values(?,?,?)',(cid,request['user']['id'],t))
                c.execute('insert or ignore into channel_members values(?,?,?)',(cid,uid,t))
        return web.json_response({'channel_id':cid})
    finally:c.close()

@routes.post('/api/files')
async def upload_file(request):
    if not request.content_type.startswith('multipart/form-data'): fail(400,'multipart required')
    try: form=await request.post()
    except Exception: fail(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField) or not getattr(f,'filename',None): fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: fail(413,'file too large')
    os.makedirs('/app/data/files',exist_ok=True)
    c=db()
    try:
        t=now()
        with tx(c):
            c.execute('insert into files(uploader_id,filename,content_type,size,data,message_id,pos,created_at) values(?,?,?,?,?,?,?,?)',(request['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),data,None,None,t))
            fid=c.execute('select last_insert_rowid()').fetchone()[0]
            with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
            r=c.execute('select * from files where id=?',(fid,)).fetchone()
        return web.json_response({'file':file_obj(r)},status=201)
    finally:c.close()
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
    c=db()
    try:
        r=c.execute('select * from files where id=?',(int(request.match_info['id']),)).fetchone()
        if not r: fail(404,'file not found')
        if r['uploader_id']!=request['user']['id']:
            if r['message_id'] is None: fail(403,'forbidden')
            mr=c.execute('select * from messages where id=?',(r['message_id'],)).fetchone()
            if not mr or not __import__('core').can_access(c,__import__('api_channels').ch(c,mr['channel_id']),request['user']['id']): fail(403,'forbidden')
        return web.json_response({'file':file_obj(r)})
    finally:c.close()
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(request):
    c=db()
    try:
        r=c.execute('select * from files where id=?',(int(request.match_info['id']),)).fetchone()
        if not r: fail(404,'file not found')
        if r['uploader_id']!=request['user']['id'] and r['message_id'] is not None:
            mc=db(); mr=mc.execute('select * from messages where id=?',(r['message_id'],)).fetchone(); allowed=bool(mr and __import__('core').can_access(mc,__import__('api_channels').ch(mc,mr['channel_id']),request['user']['id'])); mc.close()
            if not allowed: fail(403,'forbidden')
        elif r['uploader_id']!=request['user']['id'] and r['message_id'] is None: fail(403,'forbidden')
        path='/app/data/files/'+str(r['id'])
        data=open(path,'rb').read() if os.path.exists(path) else r['data']
        name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
        return web.Response(body=data,headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+name+'"'})
    finally:c.close()
import re
def group_obj(c,r):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=? order by rowid',(r['id'],)).fetchall()]}
def group_ws(c,slug):
    r=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
    if not r: fail(404,'workspace not found')
    return r
def group_member(c,wid,uid):
    return c.execute('select * from members where workspace_id=? and user_id=?',(wid,uid)).fetchone()
def validate_group(c,wid,b,creating=True):
    handle=b.get('handle') if creating else None
    if creating and (not isinstance(handle,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',handle) or handle in ('channel','here')): fail(400,'invalid handle')
    name=b.get('name')
    if name is not None and (not isinstance(name,str) or not name.strip() or len(name)>80): fail(400,'invalid name')
    ids=b.get('user_ids')
    if ids is not None:
        if not isinstance(ids,list): fail(400,'invalid user_ids')
        seen=[]
        for x in ids:
            x=as_id(x)
            if x is None or x in seen or not group_member(c,wid,x): fail(400,'invalid user_ids')
            seen.append(x)
        ids=seen
    return handle,(name if name is not None else (handle or '')),ids
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(request):
    c=db()
    try:
        w=group_ws(c,request.match_info['slug'])
        if not group_member(c,w['id'],request['user']['id']): fail(403,'forbidden')
        return web.json_response({'groups':[group_obj(c,r) for r in c.execute('select * from groups where workspace_id=? order by id',(w['id'],)).fetchall()]})
    finally:c.close()
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(request):
    b=parse_body(await request.read()); c=db()
    try:
        w=group_ws(c,request.match_info['slug'])
        if not group_member(c,w['id'],request['user']['id']): fail(403,'forbidden')
        handle,name,ids=validate_group(c,w['id'],b,True)
        t=now()
        with tx(c):
            c.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],handle,name,request['user']['id'],t))
            gid=c.execute('select last_insert_rowid()').fetchone()[0]
            for uid in ids or []: c.execute('insert into group_members values(?,?)',(gid,uid))
            r=c.execute('select * from groups where id=?',(gid,)).fetchone()
        return web.json_response({'group':group_obj(c,r)},status=201)
    finally:c.close()
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(request):
    b=parse_body(await request.read()); c=db()
    try:
        w=group_ws(c,request.match_info['slug']); r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
        if not r: fail(404,'group not found')
        if r['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: fail(403,'forbidden')
        _,name,ids=validate_group(c,w['id'],b,False)
        with tx(c):
            if 'name' in b and b['name'] is not None: c.execute('update groups set name=? where id=?',(name,r['id']))
            if 'user_ids' in b and b['user_ids'] is not None:
                c.execute('delete from group_members where group_id=?',(r['id'],))
                for uid in ids: c.execute('insert into group_members values(?,?)',(r['id'],uid))
        return web.json_response({'group':group_obj(c,c.execute('select * from groups where id=?',(r['id'],)).fetchone())})
    finally:c.close()
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(request):
    c=db()
    try:
        w=group_ws(c,request.match_info['slug']); r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],request.match_info['handle'])).fetchone()
        if not r: return web.json_response({'deleted':True})
        if r['created_by']!=request['user']['id'] and w['owner_id']!=request['user']['id']: fail(403,'forbidden')
        with tx(c):
            c.execute('delete from group_members where group_id=?',(r['id'],)); c.execute('delete from groups where id=?',(r['id'],))
        return web.json_response({'deleted':True})
    finally:c.close()

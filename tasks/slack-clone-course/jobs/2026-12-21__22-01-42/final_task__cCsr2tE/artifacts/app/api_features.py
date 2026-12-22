from aiohttp import web
import os,re
from core import db,tx,fail,parse_body,as_id,now,file_obj,user_by_id,user_obj,can_read_file
async def create_dm(req):
    b=await parse_body(req); raw=b.get('user_id'); target=as_id(raw)
    if target is None or target==req['user']['id']: fail(400,'invalid user_id')
    c=db(); user=c.execute('select id from users where id=?',(target,)).fetchone()
    if not user: fail(404,'user not found')
    low,high=sorted((req['user']['id'],target)); name='dm:%d:%d'%(low,high)
    existing=c.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
    if existing:
        cid=existing['id']; c.close(); return web.json_response({'channel_id':int(cid)})
    shared=c.execute('select min(a.workspace_id) wid from members a join members b on b.workspace_id=a.workspace_id where a.user_id=? and b.user_id=?',(req['user']['id'],target)).fetchone()
    wid=int(shared['wid']) if shared['wid'] is not None else 0
    with tx(c):
        cur=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(wid,name,1,1,'',0,req['user']['id'],now()))
        cid=cur.lastrowid
        c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,req['user']['id'],now()))
        c.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(cid,target,now()))
    c.close(); return web.json_response({'channel_id':int(cid)})

async def upload_file(req):
    if not req.content_type.startswith('multipart/form-data'): fail(400,'multipart required')
    try: form=await req.post()
    except Exception: fail(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField) or not getattr(f,'filename',None): fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: fail(413,'file too large')
    c=db(); os.makedirs('/app/data/files',exist_ok=True)
    with tx(c):
        cur=c.execute('insert into files(uploader_id,filename,content_type,size,message_id,pos,created_at) values(?,?,?,?,?,?,?)',(req['user']['id'],f.filename,f.content_type or 'application/octet-stream',len(data),None,None,now()))
        fid=cur.lastrowid
        with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
    r=c.execute('select * from files where id=?',(fid,)).fetchone(); c.close()
    return web.json_response({'file':file_obj(r)},status=201)
async def get_file(req):
    c=db(); r=c.execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'file not found')
    if not can_read_file(c,r,req['user']['id']): fail(403,'forbidden')
    out=file_obj(r); c.close(); return web.json_response({'file':out})
async def download_file(req):
    c=db(); r=c.execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'file not found')
    if not can_read_file(c,r,req['user']['id']): fail(403,'forbidden')
    path='/app/data/files/'+str(r['id'])
    try:
        data=open(path,'rb').read()
    except FileNotFoundError:
        data=b''
    name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    ctype=r['content_type']; c.close()
    return web.Response(body=data,headers={'Content-Type':ctype,'Content-Disposition':'attachment; filename="'+name+'"'})
import re
def group_obj(c,r):
    return {'id':int(r['id']),'handle':r['handle'],'name':r['name'],'member_user_ids':[int(x['user_id']) for x in c.execute('select user_id from group_members where group_id=? order by rowid',(r['id'],))]}
def valid_group_users(c,wid,vals):
    if vals is None:return []
    if not isinstance(vals,list):fail(400,'invalid user_ids')
    out=[]
    for x in vals:
        i=as_id(x)
        if i is None or not c.execute('select 1 from members where workspace_id=? and user_id=?',(wid,i)).fetchone():fail(400,'invalid user_ids')
        if i not in out:out.append(i)
    return out
async def list_groups(req):
    c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:fail(404,'workspace not found')
    if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone():fail(403,'forbidden')
    out=[group_obj(c,r) for r in c.execute('select * from groups where workspace_id=? order by id',(w['id'],))];c.close();return web.json_response({'groups':out})
async def create_group(req):
    b=await parse_body(req);h=b.get('handle')
    c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:fail(404,'workspace not found')
    if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],req['user']['id'])).fetchone():fail(403,'forbidden')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'):fail(400,'invalid handle')
    name=b.get('name');name=h if name is None else name
    if not isinstance(name,str) or not name.strip() or len(name)>80:fail(400,'invalid name')
    ids=valid_group_users(c,w['id'],b.get('user_ids'))
    try:
        with tx(c):
            cur=c.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],h,name,req['user']['id'],now()));gid=cur.lastrowid
            for i in ids:c.execute('insert into group_members(group_id,user_id) values(?,?)',(gid,i))
        r=c.execute('select * from groups where id=?',(gid,)).fetchone();out=group_obj(c,r);c.close();return web.json_response({'group':out},status=201)
    except Exception as e:
        if 'UNIQUE' in str(e):fail(409,'group exists')
        raise
async def patch_group(req):
    c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:fail(404,'workspace not found')
    r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:fail(404,'group not found')
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']:fail(403,'forbidden')
    b=await parse_body(req)
    if 'name' in b and b['name'] is not None and (not isinstance(b['name'],str) or not b['name'].strip() or len(b['name'])>80):fail(400,'invalid name')
    ids=valid_group_users(c,w['id'],b['user_ids']) if 'user_ids' in b and b['user_ids'] is not None else None
    with tx(c):
        if 'name' in b and b['name'] is not None:c.execute('update groups set name=? where id=?',(b['name'],r['id']))
        if ids is not None:
            c.execute('delete from group_members where group_id=?',(r['id'],))
            for i in ids:c.execute('insert into group_members(group_id,user_id) values(?,?)',(r['id'],i))
    r=c.execute('select * from groups where id=?',(r['id'],)).fetchone();out=group_obj(c,r);c.close();return web.json_response({'group':out})
async def delete_group(req):
    c=db();w=c.execute('select * from workspaces where slug=?',(req.match_info['slug'],)).fetchone()
    if not w:fail(404,'workspace not found')
    r=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if r and r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']:fail(403,'forbidden')
    if r:
        with tx(c):c.execute('delete from groups where id=?',(r['id'],))
    c.close();return web.json_response({'deleted':True})
async def patch_me(req):
    from zoneinfo import ZoneInfo
    from core import emit_global
    b=await parse_body(req)
    allowed={'display_name':(1,80,True),'status_text':(0,100,False),'status_emoji':(0,64,False),'avatar_url':(0,500,False),'timezone':(1,64,False)}
    vals={}
    for k,(lo,hi,nonblank) in allowed.items():
        if k in b:
            v=b[k]
            if not isinstance(v,str) or len(v)<lo or len(v)>hi or (nonblank and not v.strip()): fail(400,'invalid profile')
            if k=='timezone':
                try: ZoneInfo(v)
                except Exception: fail(400,'invalid timezone')
            vals[k]=v
    c=db()
    with tx(c):
        for k,v in vals.items(): c.execute('update users set %s=? where id=?'%(k),(v,req['user']['id']))
        r=user_by_id(c,req['user']['id'])
        emit_global(c,{'type':'user.updated','user':user_obj(r)})
    out=user_obj(user_by_id(c,req['user']['id'])); c.close()
    return web.json_response({'user':out})

from aiohttp import web
from core import *
from zoneinfo import ZoneInfo
routes=web.RouteTableDef()
@routes.patch('/api/users/me')
async def patch_me(req):
    b=await parse_body(req)
    allowed=('display_name','timezone','avatar_url','status_text','status_emoji')
    vals={}
    for k in allowed:
        if k in b:
            v=b[k]
            if not isinstance(v,str): fail(400,'invalid profile')
            if k=='display_name' and (not v.strip() or len(v)>80): fail(400,'invalid display_name')
            if k=='status_text' and len(v)>100: fail(400,'invalid status_text')
            if k=='status_emoji' and len(v)>64: fail(400,'invalid status_emoji')
            if k=='avatar_url' and len(v)>500: fail(400,'invalid avatar_url')
            if k=='timezone':
                if len(v)<1 or len(v)>64: fail(400,'invalid timezone')
                try: ZoneInfo(v)
                except Exception: fail(400,'invalid timezone')
            vals[k]=v
    with tx() as c:
        if vals:
            c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(req['user']['id'],))
    with tx() as c: emit_global(c,{'type':'user.updated','user':user_obj(user_by_id(req['user']['id']))})
    return web.json_response({'user':user_obj(user_by_id(req['user']['id']))})
@routes.post('/api/dms')
async def create_dm(req):
    b=await parse_body(req); other=as_id(b.get('user_id'))
    uid=req['user']['id']
    if other is None or other==uid: fail(400,'invalid user_id')
    if not user_by_id(other): fail(404,'user not found')
    low,high=sorted((uid,other)); name=f'dm:{low}:{high}'
    with tx() as c:
        old=c.execute('select id from channels where is_dm=1 and name=?',(name,)).fetchone()
        if old: cid=old['id']
        else:
            ws=c.execute('select min(a.workspace_id) wid from members a join members b on a.workspace_id=b.workspace_id where a.user_id=? and b.user_id=?',(uid,other)).fetchone()['wid'] or 0
            t=now()
            cid=c.execute('insert into channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) values(?,?,?,?,?,?,?,?)',(ws,name,1,1,'',0,uid,t)).lastrowid
            c.execute('insert or ignore into channel_members values(?,?,?)',(cid,uid,t))
            c.execute('insert or ignore into channel_members values(?,?,?)',(cid,other,t))
    return web.json_response({'channel_id':cid})

import os
@routes.post('/api/files')
async def upload_file(req):
    if not req.content_type.startswith('multipart/'): fail(400,'multipart required')
    try: form=await req.post()
    except Exception: fail(400,'invalid multipart')
    f=form.get('file')
    if not isinstance(f,web.FileField) or not f.filename: fail(400,'file required')
    data=f.file.read()
    if len(data)>10485760: fail(413,'file too large')
    ctype=f.content_type or 'application/octet-stream'; os.makedirs('/app/data/files',exist_ok=True); t=now()
    with tx() as x:
        fid=x.execute('insert into files(uploader_id,filename,content_type,size,message_id,pos,created_at) values(?,?,?,?,?,?,?)',(req['user']['id'],f.filename,ctype,len(data),None,None,t)).lastrowid
        with open('/app/data/files/'+str(fid),'wb') as out: out.write(data)
    return web.json_response({'file':file_obj(CONN.execute('select * from files where id=?',(fid,)).fetchone())},status=201)
def file_allowed(uid,r):
    if r['uploader_id']==uid:return True
    if r['message_id']:
        m=CONN.execute('select channel_id from messages where id=?',(r['message_id'],)).fetchone()
        return bool(m and can_access(uid,m['channel_id']))
    return False
@routes.get('/api/files/{id:[0-9]+}')
async def get_file(req):
    r=CONN.execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'file not found')
    if not file_allowed(req['user']['id'],r): fail(403,'forbidden')
    return web.json_response({'file':file_obj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def download_file(req):
    r=CONN.execute('select * from files where id=?',(int(req.match_info['id']),)).fetchone()
    if not r: fail(404,'file not found')
    if not file_allowed(req['user']['id'],r): fail(403,'forbidden')
    try: name=''.join(ch if 32<=ord(ch)<=126 and ch not in '"\\' else '_' for ch in r['filename'])
    except Exception: name='file'
    return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),headers={'Content-Type':r['content_type'],'Content-Disposition':f'attachment; filename="{name}"'})
import re
def group_obj(r):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':[x['user_id'] for x in CONN.execute('select user_id from group_members where group_id=? order by rowid',(r['id'],))]}
def group_ws(slug,uid):
    w=get_ws(slug)
    if not role_of(uid,w['id']): fail(403,'forbidden')
    return w
def valid_group_users(wid,vals):
    if vals is None:return []
    if not isinstance(vals,list):fail(400,'invalid user_ids')
    out=[]
    for v in vals:
        x=as_id(v)
        if x is None or x in out: fail(400,'invalid user_ids')
        if not CONN.execute('select 1 from members where workspace_id=? and user_id=?',(wid,x)).fetchone(): fail(400,'invalid user_ids')
        out.append(x)
    return out
@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    w=group_ws(req.match_info['slug'],req['user']['id'])
    return web.json_response({'groups':[group_obj(x) for x in CONN.execute('select * from groups where workspace_id=? order by id',(w['id'],))]})
@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    w=group_ws(req.match_info['slug'],req['user']['id']);b=await parse_body(req);h=b.get('handle')
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}',h) or h in ('channel','here'):fail(400,'invalid handle')
    n=b.get('name',h)
    if n is None:n=h
    if not isinstance(n,str) or not n.strip() or len(n)>80:fail(400,'invalid name')
    ids=valid_group_users(w['id'],b.get('user_ids') if b.get('user_ids') is not None else [])
    t=now()
    with tx() as c:
        gid=c.execute('insert into groups(workspace_id,handle,name,created_by,created_at) values(?,?,?,?,?)',(w['id'],h,n,req['user']['id'],t)).lastrowid
        for x in ids:c.execute('insert into group_members values(?,?)',(gid,x))
    return web.json_response({'group':group_obj(CONN.execute('select * from groups where id=?',(gid,)).fetchone())},status=201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    w=get_ws(req.match_info['slug']);r=CONN.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:fail(404,'group not found')
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']:fail(403,'forbidden')
    b=await parse_body(req);n=b.get('name',r['name'])
    if n is None:n=r['name']
    if not isinstance(n,str) or not n.strip() or len(n)>80:fail(400,'invalid name')
    ids=valid_group_users(w['id'],b['user_ids']) if 'user_ids' in b and b['user_ids'] is not None else None
    with tx() as c:
        c.execute('update groups set name=? where id=?',(n,r['id']))
        if ids is not None:
            c.execute('delete from group_members where group_id=?',(r['id'],))
            for x in ids:c.execute('insert into group_members values(?,?)',(r['id'],x))
    return web.json_response({'group':group_obj(CONN.execute('select * from groups where id=?',(r['id'],)).fetchone())})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    w=get_ws(req.match_info['slug']);r=CONN.execute('select * from groups where workspace_id=? and handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:return web.json_response({'deleted':True})
    if r['created_by']!=req['user']['id'] and w['owner_id']!=req['user']['id']:fail(403,'forbidden')
    with tx() as c:
        c.execute('delete from group_members where group_id=?',(r['id'],));c.execute('delete from groups where id=?',(r['id'],))
    return web.json_response({'deleted':True})

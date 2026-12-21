import re,os
from aiohttp import web
import core
routes=web.RouteTableDef()
@routes.post('/api/dms')
async def dms(request):
    uid=request['user']['id']; b=core.parse_body(await request.read())
    if 'user_id' not in b or b.get('user_id') is None: core.fail(400,'user_id required')
    other=core.as_id(b.get('user_id'))
    if other is None: core.fail(400,'invalid user_id')
    if not core.user_by_id(other): core.fail(404,'user not found')
    if other==uid: core.fail(400,'cannot DM self')
    a,z=sorted((uid,other)); shared=core.db().execute('SELECT m1.workspace_id FROM members m1 JOIN members m2 ON m2.workspace_id=m1.workspace_id WHERE m1.user_id=? AND m2.user_id=? ORDER BY m1.workspace_id LIMIT 1',(uid,other)).fetchone(); wid=shared['workspace_id'] if shared else 0; row=core.db().execute('SELECT channel_id FROM dm_pairs WHERE user_a=? AND user_b=?',(a,z)).fetchone()
    if row:return web.json_response({'channel_id':row['channel_id']})
    with core.tx() as c:
        t=core.now()
        cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic,is_archived,created_by,created_at) VALUES(?,?,?,?,?,?,?,?)',(wid,'dm:'+str(a)+':'+str(z),1,1,'',0,uid,t)).lastrowid
        c.execute('INSERT INTO dm_pairs VALUES(?,?,?)',(a,z,cid))
        c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,a,t)); c.execute('INSERT INTO channel_members VALUES(?,?,?)',(cid,z,t))
    return web.json_response({'channel_id':cid})
@routes.post('/api/files')
async def upload(request):
    uid=request['user']['id']
    if not request.content_type.startswith('multipart/'): core.fail(400,'multipart required')
    reader=await request.multipart(); part=None
    async for x in reader:
        if x.name=='file': part=x; break
    if part is None: core.fail(400,'file required')
    data=await part.read(decode=False)
    if len(data)>10*1024*1024: core.fail(413,'file too large')
    if not part.filename: core.fail(400,'filename required')
    fn=part.filename; ct=part.headers.get('Content-Type','application/octet-stream'); t=core.now()
    with core.tx() as c:
        fid=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,content,created_at) VALUES(?,?,?,?,?,?)',(uid,fn,ct,len(data),data,t)).lastrowid
    return web.json_response({'file':{'id':fid,'uploader_id':uid,'filename':fn,'content_type':ct,'size':len(data),'created_at':t}},status=201)
def fobj(r): return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}
@routes.get('/api/files/{id:[0-9]+}')
async def file_meta(request):
    r=core.db().execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r: core.fail(404,'file not found')
    if r['uploader_id']!=request['user']['id']:
        ok=core.db().execute('SELECT m.channel_id FROM message_files mf JOIN messages m ON m.id=mf.message_id WHERE mf.file_id=? AND m.deleted=0',(r['id'],)).fetchone()
        if not ok or not core.can_access(request['user']['id'],ok['channel_id']): core.fail(403,'forbidden')
    return web.json_response({'file':fobj(r)})
@routes.get('/api/files/{id:[0-9]+}/download')
async def file_download(request):
    r=core.db().execute('SELECT * FROM files WHERE id=?',(int(request.match_info['id']),)).fetchone()
    if not r: core.fail(404,'file not found')
    if r['uploader_id']!=request['user']['id']:
        ok=core.db().execute('SELECT m.channel_id FROM message_files mf JOIN messages m ON m.id=mf.message_id WHERE mf.file_id=? AND m.deleted=0',(r['id'],)).fetchone()
        if not ok or not core.can_access(request['user']['id'],ok['channel_id']): core.fail(403,'forbidden')
    return web.Response(body=r['content'],content_type=r['content_type'],headers={'Content-Disposition':'attachment; filename="'+r['filename']+'"'})

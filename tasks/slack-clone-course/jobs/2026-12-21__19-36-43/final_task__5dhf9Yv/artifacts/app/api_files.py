from aiohttp import web
from core import db, tx, now, ApiError, user_by_id
routes=web.RouteTableDef()

def fobj(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}

@routes.post('/api/files')
async def upload(request):
    if not request.content_type.startswith('multipart/'):
        raise ApiError(400,'multipart form required')
    try:
        reader=await request.multipart()
    except Exception:
        raise ApiError(400,'multipart form required')
    part=None
    async for x in reader:
        if x.name=='file':
            if not getattr(x,'filename',None): raise ApiError(400,'file required')
            part=x
            break
    if part is None: raise ApiError(400,'file required')
    data=await part.read(decode=False)
    if len(data)>10*1024*1024: raise ApiError(413,'file too large')
    ctype=part.headers.get('Content-Type','application/octet-stream')
    with tx():
        cur=db.execute('insert into files(uploader_id,filename,content_type,size,content,created_at) values(?,?,?,?,?,?)',(request['user']['id'],part.filename or 'file',ctype,len(data),data,now()))
        r=db.execute('select * from files where id=?',(cur.lastrowid,)).fetchone()
    return web.json_response({'file':fobj(r)},status=201)

@routes.get('/api/files/{id:[0-9]+}')
async def get_file(request):
    r=db.execute('select * from files where id=?',(int(request.match_info['id']),)).fetchone()
    if not r: raise ApiError(404,'file not found')
    attached=db.execute('select m.channel_id from message_files mf join messages m on m.id=mf.message_id where mf.file_id=?',(r['id'],)).fetchone()
    if (not attached and r['uploader_id'] != request['user']['id']) or (attached and not __import__('core').can_access(request['user']['id'],attached['channel_id'])): raise ApiError(403,'forbidden')
    return web.json_response({'file':fobj(r)})

@routes.get('/api/files/{id:[0-9]+}/download')
async def download(request):
    r=db.execute('select * from files where id=?',(int(request.match_info['id']),)).fetchone()
    if not r: raise ApiError(404,'file not found')
    attached=db.execute('select m.channel_id from message_files mf join messages m on m.id=mf.message_id where mf.file_id=?',(r['id'],)).fetchone()
    if (not attached and r['uploader_id'] != request['user']['id']) or (attached and not __import__('core').can_access(request['user']['id'],attached['channel_id'])): raise ApiError(403,'forbidden')
    import re
    safe=''.join(ch if 32 <= ord(ch) <= 126 and ch not in '\\"' else '_' for ch in r['filename'])
    return web.Response(body=r['content'],headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+safe+'"'})

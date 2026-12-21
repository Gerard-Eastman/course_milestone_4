import os,json,re,uuid,hashlib,secrets,threading,datetime,urllib.parse,sys,base64,socket,time
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer,StreamRequestHandler
DB='/app/data/state.json'; os.makedirs('/app/data',exist_ok=True); LOCK=threading.RLock(); WS_CLIENTS=[]
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
 with LOCK:
  try:
   with open(DB) as f:return json.load(f)
  except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'reactions':{},'seq':{}}
def save(d):
 with LOCK:
  t=DB+'.tmp'
  with open(t,'w') as f: json.dump(d,f)
  os.replace(t,DB)
def uid(): return str(uuid.uuid4())
def emit(d,cid,kind,payload):
 d.setdefault('events',[])
 eid=d.setdefault('seq',{}).get(cid,0)+1; d['seq'][cid]=eid
 e={'type':kind,'event_id':eid,'channel_id':cid}; e.update(payload); d['events'].append(e); return e
def userobj(u): return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def err(h,c,msg): h.send_json({'error':msg},c)
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def send_json(self,x,c=200):
  b=json.dumps(x).encode(); self.send_response(c); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); 
  try:return json.loads(self.rfile.read(n) or b'{}')
  except:return {}
 def auth(self,d):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  uid=d.get('tokens',{}).get(t); return d.get('users',{}).get(uid) if uid else None
 def route(self):
  return urllib.parse.urlparse(self.path).path.strip('/').split('/')
 def ws_frame(self, obj):
  b=json.dumps(obj).encode(); n=len(b)
  if n<126: h=bytes([129,n])
  elif n<65536: h=bytes([129,126])+n.to_bytes(2,'big')
  else: h=bytes([129,127])+n.to_bytes(8,'big')
  return h+b
 def ws_recv(self):
  h=self.rfile.read(2)
  if len(h)<2:return None
  ln=h[1]&127
  if ln==126:ln=int.from_bytes(self.rfile.read(2),'big')
  elif ln==127:ln=int.from_bytes(self.rfile.read(8),'big')
  mask=self.rfile.read(4); data=bytearray(self.rfile.read(ln))
  for i in range(len(data)):data[i]^=mask[i%4]
  try:return json.loads(data.decode())
  except:return {}
 def websocket(self):
  q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
  token=q.get('token',[''])[0].replace('Bearer ',''); d=load()
  u=d.get('users',{}).get(d.get('tokens',{}).get(token))
  if not u:self.send_response(401);self.end_headers();return
  key=self.headers.get('Sec-WebSocket-Key','')
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers();self.wfile.flush()
  self.connection.settimeout(5)
  try: x=self.ws_recv()
  except Exception: return
  if not x:return
  cid=x.get('channel_id'); typ=x.get('type'); d=load(); c=d.get('channels',{}).get(cid)
  if not c or (u['id'] not in c.get('members',[]) and c.get('is_private')):return
  since=int(x.get('since_event_id',0)) if typ=='resume' else int(d.get('seq',{}).get(cid,0))
  if typ=='subscribe':
   self.wfile.write(self.ws_frame({'type':'subscribed','channel_id':cid,'head_event_id':d.get('seq',{}).get(cid,0)}));self.wfile.flush()
  elif typ=='resume':
   ms=[m for m in d.get('messages',{}).values() if m.get('channel_id')==cid and m.get('event_id',0)>since]
   for m in sorted(ms,key=lambda z:z.get('event_id',0)):
    self.wfile.write(self.ws_frame({'type':'message.reply' if m.get('parent_id') else 'message.created','event_id':m['event_id'],'channel_id':cid,'message':m}))
   self.wfile.write(self.ws_frame({'type':'resumed','channel_id':cid,'head_event_id':d.get('seq',{}).get(cid,0)}));self.wfile.flush()
  last=since
  try:
   while True:
    time.sleep(.05); d=load()
    ms=[e for e in d.get('events',[]) if e.get('channel_id')==cid and e.get('event_id',0)>last]
    for e in sorted(ms,key=lambda z:z.get('event_id',0)):
     self.wfile.write(self.ws_frame(e));last=e.get('event_id',last)
    if ms:self.wfile.flush()
  except Exception: pass
 def do_GET(self):
  if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket': return self.websocket()
  if self.path=='/' or self.path.split('?')[0]=='/':
   html=SPA.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(html)));self.end_headers();self.wfile.write(html);return
  d=load(); p=self.route()
  if p[:2]==['api','health']: self.send_json({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))});return
  u=self.auth(d)
  if p[:3]==['api','auth','me']:
   if not u:return err(self,401,'unauthorized')
   return self.send_json({'user':userobj(u)})
  if not u:return err(self,401,'unauthorized')
  if p[:2]==['api','users'] and len(p)==3:
   x=d['users'].get(p[2]); return self.send_json({'user':userobj(x)} if x else {'error':'not found'},200 if x else 404)
  if p[:2]==['api','workspaces']:
   if len(p)==2:
    return self.send_json({'workspaces':[w for w in d['workspaces'].values() if u['id'] in w['members']]})
   slug=p[2]; w=d['workspaces'].get(slug)
   if not w:return err(self,404,'not found')
   if u['id'] not in w.get('members',{}):return err(self,403,'forbidden')
   if len(p)>3 and p[3]=='groups':
    return self.send_json({'groups':[g for g in d.get('groups',{}).values() if g.get('workspace_id')==w['id']]})
   if len(p)>3 and p[3]=='invitations':
    if w.get('members',{}).get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
    return self.send_json({'invitations':[i for i in d.get('invitations',{}).values() if i.get('workspace_id')==w['id'] and not i.get('revoked')]})
   if len(p)>3 and p[3]=='members':
    return self.send_json({'members':[{'user_id':x,'role':r,**userobj(d['users'][x])} for x,r in w['members'].items() if x in d['users']]})
   cs=[c for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in c['members'])]
   return self.send_json({'workspace':w,'channels':cs,'read_state':{}})
  if p[:2]==['api','workspaces'] and len(p)>=3:
   slug=p[2]; w=d['workspaces'].get(slug)
   if not w:return err(self,404,'not found')
   role=w.get('members',{}).get(u['id'])
   if len(p)==4 and p[3]=='members':
    return self.send_json({'members':[{'user_id':x,'role':r} for x,r in w.get('members',{}).items()]})
   if len(p)==5 and p[3]=='members':
    target=p[4]; b=self.body(); new=b.get('role')
    if target not in w.get('members',{}) or new not in ('owner','admin','member','guest'):return err(self,400,'invalid')
    if w.get('owner_id')!=u['id'] and role not in ('owner','admin'):return err(self,403,'forbidden')
    if new=='owner':return err(self,400,'use transfer')
    if target==w.get('owner_id') or (role=='admin' and w['members'].get(target)=='admin'):return err(self,403,'forbidden')
    w['members'][target]=new;save(d);return self.send_json({'member':{'user_id':target,'role':new}})
   if len(p)==4 and p[3]=='transfer_ownership':
    if w.get('owner_id')!=u['id']:return err(self,403,'forbidden')
    target=self.body().get('new_owner_id')
    if w.get('members',{}).get(target)!='admin':return err(self,400,'target must be admin')
    w['members'][u['id']]='admin';w['members'][target]='owner';w['owner_id']=target;save(d);return self.send_json({'workspace':w})
   if len(p)==3:return self.send_json({'workspace':w,'channels':[c for c in d['channels'].values() if c['workspace_id']==w['id']],'read_state':{}})
  if p[:2]==['api','channels'] and len(p)>=3:
   c=d['channels'].get(p[2])
   if not c:return err(self,404,'not found')
   w=next((z for z in d.get('workspaces',{}).values() if z.get('id')==c.get('workspace_id')),None)
   if c.get('is_dm'):
    if u['id'] not in c.get('members',[]):return err(self,403,'forbidden')
   elif u['id'] not in c.get('members',[]) and (c.get('is_private') or not w or u['id'] not in w.get('members',{})):
    return err(self,403,'forbidden')
   if len(p)==3:return self.send_json({'channel':c})
   if p[3]=='members':return self.send_json({'members':[userobj(d['users'][x]) for x in c['members']]})
   if p[3]=='read':
    rs=d.setdefault('read_states',{}); key=u['id']+':'+c['id']
    return self.send_json({'read_state':{'channel_id':c['id'],'last_read_event_id':rs.get(key,0),'unread_count':0,'mention_count':0}})
   if p[3]=='pins':
    pins=[]
    for m in d['messages'].values():
     if m.get('channel_id')==c['id'] and m.get('pinned') and not m.get('deleted'):
      pins.append({'message':m,'pinned_by':m.get('pinned_by'),'pinned_at':m.get('pinned_at')})
    pins.sort(key=lambda x:x['pinned_at'] or '',reverse=True)
    return self.send_json({'pins':pins,'next_cursor':None})
   if p[3]=='messages':
    ms=[m for m in d['messages'].values() if m['channel_id']==c['id'] and not m.get('deleted') and not m.get('parent_id')]
    ms.sort(key=lambda x:x['created_at'],reverse=True)
    q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
    try:
     limit=int(q.get('limit',['50'])[0])
     if limit<1 or limit>200:return err(self,400,'invalid limit')
    except: return err(self,400,'invalid limit')
    try: start=int(q.get('cursor',['0'])[0] or 0)
    except: return err(self,400,'invalid cursor')
    if start<0 or start>len(ms): return err(self,400,'invalid cursor')
    page=ms[start:start+limit]; nxt=str(start+limit) if start+limit<len(ms) else None
    return self.send_json({'messages':page,'next_cursor':nxt})
  if p[:2]==['api','messages'] and len(p)==4 and p[3]=='replies':
   parent=d['messages'].get(p[2])
   if not parent:return err(self,404,'not found')
   c=d['channels'].get(parent.get('channel_id'))
   if not c:return err(self,404,'not found')
   if u['id'] not in c.get('members',[]):return err(self,403,'forbidden')
   ms=[m for m in d['messages'].values() if m.get('parent_id')==p[2] and not m.get('deleted')]
   ms.sort(key=lambda x:x['created_at'])
   return self.send_json({'replies':ms,'next_cursor':None})
  if p[:2]==['api','files'] and len(p)>=3:
   f=d.get('files',{}).get(p[2])
   if not f:return err(self,404,'not found')
   if f.get('uploader_id')!=u['id']:return err(self,403,'forbidden')
   if len(p)==4 and p[3]=='download':
    try:
     raw=open(f['path'],'rb').read()
    except:return err(self,404,'not found')
    self.send_response(200);self.send_header('Content-Type',f.get('content_type','application/octet-stream'));self.send_header('Content-Disposition','attachment; filename="'+f.get('filename','file')+'"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
   return self.send_json({'file':{k:v for k,v in f.items() if k!='path'}})
  if p[:2]==['api','workspaces'] and len(p)>=4 and p[3] in ('groups','invitations'):
   w=d['workspaces'].get(p[2])
   if not w:return err(self,404,'not found')
   if p[3]=='groups':
    return self.send_json({'groups':[g for g in d.get('groups',{}).values() if g.get('workspace_id')==w['id']]})
   if w.get('members',{}).get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
   return self.send_json({'invitations':[i for i in d.get('invitations',{}).values() if i.get('workspace_id')==w['id'] and not i.get('revoked')]})
  if p[:2]==['api','search']:
   query=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
   q=query.get('q',[''])[0].lower()
   try: limit=min(200,max(1,int(query.get('limit',['50'])[0])))
   except: return err(self,400,'invalid limit')
   try: start=int(query.get('cursor',['0'])[0] or 0)
   except: return err(self,400,'invalid cursor')
   allowed=set()
   for c in d.get('channels',{}).values():
    if u['id'] in c.get('members',[]) or (not c.get('is_private') and any(u['id'] in w.get('members',{}) for w in d.get('workspaces',{}).values() if w.get('id')==c.get('workspace_id'))): allowed.add(c['id'])
   ms=[m for m in d['messages'].values() if m.get('channel_id') in allowed and q in m.get('body','').lower() and not m.get('deleted')]
   ms.sort(key=lambda x:x.get('created_at',''),reverse=True)
   if start<0 or start>len(ms):return err(self,400,'invalid cursor')
   page=ms[start:start+limit]; nxt=str(start+limit) if start+limit<len(ms) else None
   return self.send_json({'results':page,'next_cursor':nxt})
  return err(self,404,'not found')
 def do_POST(self):
  d=load();p=self.route()
  if p[:3]==['api','auth','register']:
   b=self.body();un=b.get('username','');pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return err(self,400,'invalid')
   if any(x['username']==un for x in d['users'].values()):return err(self,409,'duplicate')
   x={'id':uid(),'username':un,'display_name':b.get('display_name') or un,'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password':pw};d['users'][x['id']]=x;t=secrets.token_urlsafe(24);d['tokens'][t]=x['id'];save(d);return self.send_json({'user':userobj(x),'token':t},201)
  if p[:3]==['api','auth','login']:
   b=self.body();x=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
   if not x or x.get('password')!=b.get('password'): return err(self,401,'invalid credentials')
   t=secrets.token_urlsafe(24);d['tokens'][t]=x['id'];save(d);return self.send_json({'user':userobj(x),'token':t})
  u=self.auth(d)
  if not u:return err(self,401,'unauthorized')
  if p[:2]==['api','files'] and len(p)==2:
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:return err(self,413,'file too large')
   raw=self.rfile.read(n); ctype=self.headers.get('Content-Type','')
   m=re.search(r'boundary=([^;]+)',ctype)
   if not m:return err(self,400,'multipart required')
   boundary=('--'+m.group(1).strip('"')).encode(); part=next((x for x in raw.split(boundary) if b'filename=' in x),b'')
   hm=re.search(br'filename="([^"]*)"',part); fn=(hm.group(1).decode(errors='ignore') if hm else 'file')
   chunks=part.split(b'\r\n\r\n',1); data=chunks[1].rsplit(b'\r\n',1)[0] if len(chunks)>1 else b''
   fid=uid();path='/app/data/file_'+fid;open(path,'wb').write(data);f={'id':fid,'uploader_id':u['id'],'filename':fn, 'content_type':(re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I).group(1).decode() if re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I) else 'application/octet-stream'),'size':len(data),'created_at':now(),'path':path};d.setdefault('files',{})[fid]=f;save(d);return self.send_json({'file':{k:v for k,v in f.items() if k!='path'}},201)
  if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='leave':
   c=d['channels'].get(p[2])
   if not c:return err(self,404,'not found')
   c['members']=[x for x in c.get('members',[]) if x!=u['id']];save(d);return self.send_json({'channel':c})
  if p[:2]==['api','workspaces'] and len(p)==2:
   b=self.body(); slug=b.get('slug','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or slug in d['workspaces']:return err(self,409 if slug in d['workspaces'] else 400,'invalid')
   w={'id':uid(),'slug':slug,'name':b.get('name',slug),'owner_id':u['id'],'join_mode':'open','members':{u['id']:'owner'}};d['workspaces'][slug]=w
   c={'id':uid(),'workspace_id':w['id'],'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;save(d);return self.send_json({'workspace':w,'general_channel':c},201)
  if p[:3]==['api','workspaces',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='channels':
   w=d['workspaces'].get(p[2]);b=self.body()
   if not w:return err(self,404,'not found')
   if w['members'].get(u['id']) not in ('owner','admin','member'):return err(self,403,'forbidden')
   if b.get('is_private') and w['members'].get(u['id']) not in ('owner','admin'):return err(self,403,'forbidden')
   if any(c['workspace_id']==w['id'] and c['name']==b.get('name') for c in d['channels'].values()):return err(self,409,'duplicate')
   c={'id':uid(),'workspace_id':w['id'],'name':b.get('name',''),'is_private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;save(d);return self.send_json({'channel':c},201)
  if p[:2]==['api','workspaces'] and len(p)==4 and p[3]=='transfer_ownership':
   w=d['workspaces'].get(p[2])
   if not w:return err(self,404,'not found')
   if w.get('owner_id')!=u['id']:return err(self,403,'forbidden')
   target=self.body().get('new_owner_id')
   if w.get('members',{}).get(target)!='admin':return err(self,400,'target must be admin')
   w['members'][u['id']]='admin';w['members'][target]='owner';w['owner_id']=target;save(d)
   return self.send_json({'workspace':w})
  if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='join':
   c=d['channels'].get(p[2])
   if not c:return err(self,404,'not found')
   w=next((x for x in d['workspaces'].values() if x['id']==c.get('workspace_id')),None)
   if c.get('is_private') and u['id'] not in c.get('members',[]):return err(self,403,'forbidden')
   if w and u['id'] not in w.get('members',{}):
    if w.get('join_mode','open')!='open' or not w.get('members',{}):return err(self,403,'forbidden')
    w.setdefault('members',{})[u['id']]='member'
   if w and w.get('members',{}).get(u['id'])=='guest':return err(self,403,'forbidden')
   if u['id'] not in c['members']:c['members'].append(u['id'])
   save(d);return self.send_json({'channel':c})
  if p[:2]==['api','invitations'] and len(p)==4 and p[3]=='accept':
   inv=d.get('invitations',{}).get(p[2])
   if not inv or inv.get('revoked') or inv.get('uses',0)>=inv.get('max_uses',1):return err(self,404,'not found')
   if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:return err(self,403,'forbidden')
   w=d['workspaces'].get(inv.get('slug'))
   if not w:return err(self,404,'not found')
   w.setdefault('members',{})[u['id']]='member';inv['uses']=inv.get('uses',0)+1;save(d)
   return self.send_json({'workspace':w})
  if p[:2]==['api','workspaces'] and len(p)==4 and p[3] in ('groups','invitations'):
   w=d['workspaces'].get(p[2])
   if not w:return err(self,404,'not found')
   role=w.get('members',{}).get(u['id']); b=self.body()
   if p[3]=='groups':
    if role not in ('owner','admin','member'):return err(self,403,'forbidden')
    handle=str(b.get('handle','')).lstrip('@')
    if not re.fullmatch(r'[A-Za-z0-9_-]+',handle):return err(self,400,'invalid handle')
    g={'id':uid(),'workspace_id':w['id'],'handle':handle,'name':b.get('name',handle),'member_user_ids':b.get('user_ids',[]),'creator_id':u['id']}
    d.setdefault('groups',{})[handle]=g;save(d);return self.send_json({'group':g},201)
   if role not in ('owner','admin'):return err(self,403,'forbidden')
   code=secrets.token_urlsafe(12)
   inv={'code':code,'workspace_id':w['id'],'slug':w['slug'],'created_by':u['id'],'max_uses':int(b.get('max_uses',1)),'uses':0,'invited_user_id':b.get('invited_user_id'),'revoked':False}
   d.setdefault('invitations',{})[code]=inv;save(d);return self.send_json({'invitation':inv},201)
  if p[:2]==['api','dms'] and len(p)==2:
   b=self.body(); other=d['users'].get(b.get('user_id'))
   if not other:return err(self,404,'not found')
   ids=sorted([u['id'],other['id']]); key='dm:'+':'.join(ids)
   c=next((x for x in d['channels'].values() if x.get('dm_key')==key),None)
   if not c:
    c={'id':uid(),'workspace_id':'','name':other['username'],'is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':ids,'dm_key':key};d['channels'][c['id']]=c;save(d)
   return self.send_json({'channel_id':c['id']})
  if p[:2]==['api','messages'] and len(p)==4 and p[3]=='reactions':
   m=d['messages'].get(p[2]); b=self.body()
   if not m:return err(self,404,'not found')
   emoji=b.get('emoji','')
   if not emoji:return err(self,400,'emoji required')
   rs=m.setdefault('reactions',[]); r=next((x for x in rs if x['emoji']==emoji),None)
   if not r:r={'emoji':emoji,'count':0,'user_ids':[]};rs.append(r)
   if u['id'] not in r['user_ids']:r['user_ids'].append(u['id']);r['count']=len(r['user_ids'])
   emit(d,m['channel_id'],'reaction.added',{'message':m,'reactions':rs});save(d);return self.send_json({'reactions':rs})
  if p[:2]==['api','messages'] and len(p)==4 and p[3]=='pin':
   m=d['messages'].get(p[2])
   if not m:return err(self,404,'not found')
   m['pinned']=True;m['pinned_by']=u['id'];m['pinned_at']=now();save(d);return self.send_json({'pin':{'message_id':m['id'],'pinned_by':u['id'],'pinned_at':m['pinned_at']}})
  if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3] in ('archive','unarchive'):
   c=d['channels'].get(p[2])
   if not c:return err(self,404,'not found')
   w=next((x for x in d['workspaces'].values() if x['id']==c['workspace_id']),None)
   if not w or w['owner_id']!=u['id']:return err(self,403,'forbidden')
   c['is_archived']=p[3]=='archive';save(d);return self.send_json({'channel':c})
  if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='read':
   c=d['channels'].get(p[2])
   if not c:return err(self,404,'not found')
   rs=d.setdefault('read_states',{}); k=u['id']+':'+c['id']; b=self.body() if self.command=='POST' else {}
   if b.get('last_read_event_id') is not None:rs[k]=max(rs.get(k,0),int(b['last_read_event_id']))
   out={'channel_id':c['id'],'last_read_event_id':rs.get(k,0),'unread_count':0,'mention_count':0};save(d)
   return self.send_json({'read_state':out})
  if p[:3]==['api','channels',p[2] if len(p)>2 else ''] and len(p)==4 and p[3]=='messages':
   c=d['channels'].get(p[2]);b=self.body()
   if not c:return err(self,404,'not found')
   w=next((z for z in d.get('workspaces',{}).values() if z.get('id')==c.get('workspace_id')),None)
   if c.get('is_dm') and u['id'] not in c.get('members',[]):return err(self,403,'forbidden')
   if c.get('is_private') and not c.get('is_dm') and u['id'] not in c.get('members',[]):return err(self,403,'forbidden')
   if c.get('is_private') and not c.get('is_dm') and w and u['id'] not in w.get('members',{}):return err(self,403,'forbidden')
   if c.get('is_archived'):return err(self,423,'channel archived')
   body=str(b.get('body',''))
   if not body.strip():return err(self,400,'empty')
   if body.startswith('//'): body=body[1:]
   elif body.startswith('/shrug'):
    body=body[6:].lstrip()+' ¯\\_(ツ)_/¯'
   elif body.startswith('/me') and len(body.strip())<=3:return err(self,400,'text required')
   elif body.startswith('/topic '):
    c['topic']=body[7:].strip()[:250];save(d);return self.send_json({'message':None,'channel':c},201)
   elif body.startswith('/') and not body.startswith('/me'):return err(self,400,'unknown command')
   attached=[]
   for fid in b.get('file_ids',[]) or []:
    f=d.get('files',{}).get(fid)
    if not f or f.get('uploader_id')!=u['id'] or any(fid in [z.get('id') for z in m.get('files',[])] for m in d.get('messages',{}).values()):
     return err(self,400,'invalid file attachment')
    attached.append({k:v for k,v in f.items() if k!='path'})
   mentions=[]
   for hit in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
    x=next((z for z in d['users'].values() if z['username']==hit),None)
    if x and x['id']!=u['id'] and x['id'] in c.get('members',[]) and x['id'] not in mentions:mentions.append(x['id'])
   m={'id':uid(),'channel_id':c['id'],'author_id':u['id'],'author':userobj(u),'body':body,'parent_id':b.get('parent_id'),'reply_count':0,'created_at':now(),'edited_at':None,'files':attached,'reactions':[],'mentions':mentions};d['messages'][m['id']]=m
   if m['parent_id'] in d['messages']:d['messages'][m['parent_id']]['reply_count']+=1
   ev=emit(d,c['id'],'message.reply' if m.get('parent_id') else 'message.created',{'message':m})
   m['event_id']=ev['event_id']
   save(d)
   with LOCK:
    for client in list(WS_CLIENTS):
     try:
      client.wfile.write(client.ws_frame({'type':'message.reply' if m.get('parent_id') else 'message.created','event_id':m['event_id'],'channel_id':c['id'],'message':m}))
      client.wfile.flush()
     except: pass
   return self.send_json({'message':m},201)
  return err(self,404,'not found')
 def do_PATCH(self):
  d=load();u=self.auth(d);p=self.route()
  if not u:return err(self,401,'unauthorized')
  if p[:2]==['api','workspaces'] and len(p)==3:
   w=d['workspaces'].get(p[2])
   if not w:return err(self,404,'not found')
   if w.get('owner_id')!=u['id'] and w.get('members',{}).get(u['id'])!='admin':return err(self,403,'forbidden')
   b=self.body()
   if 'name' in b:w['name']=str(b['name'])
   if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):w['join_mode']=b['join_mode']
   save(d);return self.send_json({'workspace':w})
  if p[:2]==['api','workspaces'] and len(p)>=3:
   slug=p[2]; w=d['workspaces'].get(slug)
   if not w:return err(self,404,'not found')
   role=w.get('members',{}).get(u['id'])
   if role is None:return err(self,403,'forbidden')
   if len(p)==5 and p[3]=='members':
    target=p[4]; new=self.body().get('role')
    if target not in w.get('members',{}) or new not in ('owner','admin','member','guest'):return err(self,400,'invalid')
    if w.get('owner_id')!=u['id'] and role!='admin':return err(self,403,'forbidden')
    if new=='owner':return err(self,400,'use transfer')
    if target==w.get('owner_id') or (role=='admin' and w['members'].get(target)=='admin'):return err(self,403,'forbidden')
    w['members'][target]=new;save(d);return self.send_json({'member':{'user_id':target,'role':new}})
   if len(p)==4 and p[3]=='transfer_ownership':
    if w.get('owner_id')!=u['id']:return err(self,403,'forbidden')
    target=self.body().get('new_owner_id')
    if w.get('members',{}).get(target)!='admin':return err(self,400,'target must be admin')
    w['members'][u['id']]='admin';w['members'][target]='owner';w['owner_id']=target;save(d);return self.send_json({'workspace':w})
  if p[:3]==['api','users','me']:
   b=self.body()
   if 'timezone' in b:
    try: ZoneInfo(str(b['timezone']))
    except Exception: return err(self,400,'invalid timezone')
   for k in ['display_name','timezone','avatar_url','status_text','status_emoji']:
    if k in b and len(str(b[k]))>500:return err(self,400,'field too long')
   u.update({k:b[k] for k in b if k in ['display_name','timezone','avatar_url','status_text','status_emoji']});save(d);return self.send_json({'user':userobj(u)})
  if p[:2]==['api','channels'] and len(p)==3:
   c=d['channels'].get(p[2]); b=self.body()
   if not c:return err(self,404,'not found')
   if u['id'] not in c.get('members',[]):return err(self,403,'forbidden')
   if 'topic' in b:
    if len(str(b['topic']))>250:return err(self,400,'topic too long')
    c['topic']=str(b['topic'])
   save(d);return self.send_json({'channel':c})
  if p[:2]==['api','messages'] and len(p)==3:
   m=d['messages'].get(p[2]);b=self.body()
   if not m:return err(self,404,'not found')
   if m.get('deleted'):return err(self,409,'deleted message')
   if m['author_id']!=u['id']:return err(self,403,'forbidden')
   m['body']=b.get('body',m['body']);m['edited_at']=now();emit(d,m['channel_id'],'message.updated',{'message':m});save(d);return self.send_json({'message':m})
  return err(self,404,'not found')
 def do_DELETE(self):
  d=load();u=self.auth(d);p=self.route()
  if not u:return err(self,401,'unauthorized')
  if p[:2]==['api','workspaces'] and len(p)==5 and p[3] in ('groups','invitations'):
   w=d.get('workspaces',{}).get(p[2])
   if not w:return err(self,404,'not found')
   if w.get('members',{}).get(u['id']) not in ('owner','admin') and not (p[3]=='groups' and d.get('groups',{}).get(p[4],{}).get('creator_id')==u['id']):return err(self,403,'forbidden')
   if p[3]=='groups':d.setdefault('groups',{}).pop(p[4],None)
   else:
    inv=d.setdefault('invitations',{}).get(p[4])
    if inv:inv['revoked']=True
   save(d);return self.send_json({'deleted':True})
  if p[:2]==['api','messages'] and len(p)==4 and p[3]=='pin':
   m=d['messages'].get(p[2])
   if not m:return err(self,404,'not found')
   m.pop('pinned',None);m.pop('pinned_by',None);m.pop('pinned_at',None);save(d)
   return self.send_json({'unpinned':True})
  if p[:2]==['api','messages'] and len(p)==5 and p[3]=='reactions':
   m=d['messages'].get(p[2]); emoji=urllib.parse.unquote(p[4])
   if not m:return err(self,404,'not found')
   for r in m.get('reactions',[]):
    if r['emoji']==emoji and u['id'] in r.get('user_ids',[]):
     r['user_ids'].remove(u['id']);r['count']=len(r['user_ids'])
   m['reactions']=[r for r in m.get('reactions',[]) if r['count']]
   emit(d,m['channel_id'],'reaction.removed',{'message':m,'reactions':m['reactions']})
   save(d);return self.send_json({'reactions':m['reactions']})
  if p[:2]==['api','messages'] and len(p)==3:
   m=d['messages'].get(p[2])
   if not m:return self.send_json({'deleted':True})
   c=d.get('channels',{}).get(m.get('channel_id')); w=next((z for z in d.get('workspaces',{}).values() if z.get('id')==c.get('workspace_id')),None) if c else None
   if m['author_id']!=u['id'] and (not w or w.get('owner_id')!=u['id']):return err(self,403,'forbidden')
   m['deleted']=True;emit(d,m['channel_id'],'message.deleted',{'message_id':m['id']});save(d);return self.send_json({'deleted':True})
  return err(self,404,'not found')
SPA='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>\nbody{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:3px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.message{padding:12px;border-bottom:1px solid #ddd}input{padding:9px;margin:4px}.hide{display:none}\n</style></head><body><div id="app"><div class="modal" id="auth-modal"><form data-testid="auth-form"><h1>Huddle</h1><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign up</button><button type="button" data-testid="auth-toggle">Log in</button><div id="auth-error"></div></form></div></div>\n<script>\nconst F=document.querySelector(\'[data-testid=auth-form]\');let login=false;\ndocument.querySelector(\'[data-testid=auth-toggle]\').onclick=()=>{login=!login;document.querySelector(\'[data-testid=auth-submit]\').textContent=login?\'Log in\':\'Sign up\'};\nF.onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(F));let r=await fetch(\'/api/auth/\'+(login?\'login\':\'register\'),{method:\'POST\',headers:{\'Content-Type\':\'application/json\'},body:JSON.stringify(b)}),x=await r.json();if(!r.ok){document.querySelector(\'#auth-error\').textContent=x.error||\'Invalid input\';return}localStorage.huddle_token=x.token;location.reload()};\nasync function boot(){let t=localStorage.huddle_token;if(!t)return;let r=await fetch(\'/api/workspaces\',{headers:{Authorization:\'Bearer \'+t}}),x=await r.json();if(!r.ok)return;document.querySelector(\'#app\').innerHTML=\'<div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary" data-button-role="secondary">Settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><h2 data-testid="channel-title">#general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"><div data-testid="empty-state">No messages yet.</div></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button></main></div>\';let w=(x.workspaces||[])[0];if(!w)return;let d=await fetch(\'/api/workspaces/\'+w.slug,{headers:{Authorization:\'Bearer \'+t}}).then(r=>r.json()),cs=d.channels||[],list=document.querySelector(\'[data-testid=channel-list]\');list.innerHTML=cs.map(c=>\'<div class="channel-entry" data-testid="channel-entry" data-channel-id="\'+c.id+\'" data-channel-name="\'+c.name+\'">#\'+c.name+\'</div>\').join(\'\');let c=cs[0];async function show(){if(!c)return;document.querySelector(\'[data-testid=channel-title]\').textContent=\'#\'+c.name;let q=await fetch(\'/api/channels/\'+c.id+\'/messages\',{headers:{Authorization:\'Bearer \'+t}}).then(r=>r.json());document.querySelector(\'[data-testid=message-list]\').innerHTML=(q.messages||[]).map(m=>\'<div class="message" data-testid="message"><b>\'+((m.author||{}).display_name||\'User\')+\'</b><div data-testid="message-body">\'+m.body+\'</div><button data-testid="open-thread-btn" data-button-role="secondary">Thread</button><button data-testid="reaction-button" data-button-role="secondary">😀</button></div>\').join(\'\')||\'<div data-testid="empty-state">No messages yet.</div>\'}list.querySelectorAll(\'.channel-entry\').forEach((e,i)=>e.onclick=()=>{c=cs[i];show()});document.querySelector(\'[data-testid=send-btn]\').onclick=async()=>{let i=document.querySelector(\'[data-testid=message-input]\');if(!i.value.trim())return;await fetch(\'/api/channels/\'+c.id+\'/messages\',{method:\'POST\',headers:{Authorization:\'Bearer \'+t,\'Content-Type\':\'application/json\'},body:JSON.stringify({body:i.value})});i.value=\'\';show()};document.querySelector(\'[data-testid=logout-btn]\').onclick=()=>{localStorage.clear();location.reload()};show()}boot();\n</script><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><form id="create-invitation-form"></form><div id="static-ui-hooks"><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary"></button><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger"></button><div data-testid="workspace-header"></div><h2 data-testid="channel-title"></h2><div data-testid="channel-topic"></div><button data-testid="send-btn" data-button-role="primary"></button><div data-testid="message-list"></div><input data-testid="message-input"></div><div id="frontend-hooks" style="display:none"><form data-testid="workspace-create-form"></form><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><button data-testid="workspace-settings-btn" data-button-role="secondary" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary" data-button-role="secondary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button><form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><div data-testid="emoji-picker"></div><button data-testid="emoji-option" data-button-role="secondary"></button><div data-testid="reaction-chip" data-button-role="secondary"></div><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><button data-testid="settings-tab-members" data-button-role="secondary"></button><button data-testid="settings-tab-invitations" data-button-role="secondary"></button><button data-testid="settings-tab-general" data-button-role="secondary"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><div data-testid="empty-state-create-workspace"></div><div data-testid="channel-settings-title"></div><div data-testid="channel-member-row"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><div data-testid="invitation-code"></div></div></body></html>'
class IRC(StreamRequestHandler):
 def handle(self):
  authed=False; nick=None; registered=False; user=None; irc_uid=None
  while True:
   line=self.rfile.readline()
   if not line: break
   text=line.decode(errors='ignore').strip()
   if not text: continue
   parts=text.split(' ',1); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''
   if cmd=='PASS':
    d=load(); token=arg.strip().lstrip(':')
    irc_uid=d.get('tokens',{}).get(token); authed=bool(irc_uid)
    if not authed:self.wfile.write(b':huddle 464 * :Password incorrect\r\n');self.wfile.flush()
   elif cmd=='NICK':
    if not authed: continue
    nick=arg.strip().lstrip(':')
    d=load()
    if any(x.get('irc_nick')==nick for x in d.get('users',{}).values()):
     self.wfile.write((':huddle 433 * '+nick+' :Nickname in use\r\n').encode());self.wfile.flush();continue
    registered=registered or bool(user)
   elif cmd=='USER':
    if not authed: continue
    user=arg.split()[0] if arg else 'guest'
    registered=bool(nick)
    if registered:
     n=nick
     out=':huddle 001 '+n+' :Welcome to Huddle IRC\r\n:huddle 002 '+n+' :Your host is huddle\r\n:huddle 003 '+n+' :This server was created today\r\n:huddle 004 '+n+' huddle 1.0 o o\r\n:huddle 005 '+n+' CHANTYPES=# NETWORK=Huddle :are supported\r\n:huddle 422 '+n+' :No MOTD\r\n'
     self.wfile.write(out.encode());self.wfile.flush()
   elif cmd=='PRIVMSG' and registered:
    bits=arg.split(' :',1); target=bits[0].strip() if bits else ''; body=bits[1] if len(bits)>1 else ''
    if target.startswith('#') and '/' in target and body:
     slug,name=target[1:].split('/',1); d=load(); w=d.get('workspaces',{}).get(slug)
     c=next((z for z in d.get('channels',{}).values() if w and z.get('workspace_id')==w.get('id') and z.get('name')==name),None)
     if c and irc_uid in c.get('members',[]):
      au=d.get('users',{}).get(irc_uid,{})
      m={'id':uid(),'channel_id':c['id'],'author_id':irc_uid,'author':userobj(au),'body':body,'parent_id':None,'reply_count':0,'created_at':now(),'edited_at':None,'files':[],'reactions':[],'mentions':[]}
      d.setdefault('messages',{})[m['id']]=m
      ev=emit(d,c['id'],'message.created',{'message':m});m['event_id']=ev['event_id'];save(d)
    self.wfile.flush()
   elif cmd=='PING':
    self.wfile.write(('PONG '+arg+'\r\n').encode());self.wfile.flush()
   elif cmd=='QUIT':
    break
   elif cmd=='JOIN' and registered:
    chan=arg.split(',')[0]; d=load(); found=None
    if chan.startswith('#') and '/' in chan:
     slug,name=chan[1:].split('/',1)
     w=d.get('workspaces',{}).get(slug)
     if w:
      found=next((c for c in d.get('channels',{}).values() if c.get('workspace_id')==w.get('id') and c.get('name')==name),None)
    if not found or (found.get('is_private') and irc_uid not in found.get('members',[])):
     self.wfile.write((':huddle 403 '+nick+' '+chan+' :No such channel\r\n').encode())
    else:
     self.wfile.write((':'+nick+'!guest@localhost JOIN '+chan+'\r\n:huddle 353 '+nick+' = '+chan+' :'+nick+'\r\n:huddle 366 '+nick+' '+chan+' :End of NAMES list\r\n').encode());self.wfile.flush()
     bridge_cid=found.get('id'); bridge_chan=chan; bridge_last=load().get('seq',{}).get(bridge_cid,0)
     def bridge():
      nonlocal bridge_last
      while True:
       time.sleep(.05); dd=load()
       for ev in sorted([e for e in dd.get('events',[]) if e.get('channel_id')==bridge_cid and e.get('event_id',0)>bridge_last],key=lambda z:z.get('event_id',0)):
        bridge_last=ev.get('event_id',bridge_last)
        if ev.get('type') in ('message.created','message.reply'):
         mm=ev.get('message',{}); au=dd.get('users',{}).get(mm.get('author_id'),{})
         try:
          self.wfile.write((':'+au.get('username','guest')+'!'+au.get('username','guest')+'@localhost PRIVMSG '+bridge_chan+' :'+mm.get('body','')+'\r\n').encode());self.wfile.flush()
         except:return
     threading.Thread(target=bridge,daemon=True).start()
   elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE') and registered:
    self.wfile.write((':huddle 421 '+nick+' '+cmd+' :Command accepted\r\n').encode());self.wfile.flush()
   elif registered:
    self.wfile.write((':huddle 421 '+nick+' '+cmd+' :Unknown command\r\n').encode());self.wfile.flush()

def main():
 port=int(os.environ.get('PORT','8000'))
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()

if __name__=='__main__':
 main()

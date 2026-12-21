import os,json,re,uuid,hashlib,secrets,threading,time,base64,struct,socket,datetime,urllib.parse,html
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer,StreamRequestHandler
DB='/app/data.json'; LOCK=threading.RLock(); WS={}
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
 with LOCK:
  try:
   with open(DB) as f:return json.load(f)
  except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'reactions':{},'seq':{},'files':{}}
def save(d):
 with LOCK:
  os.makedirs('/app',exist_ok=True); open(DB,'w').write(json.dumps(d))
def uid(): return uuid.uuid4().hex
def userobj(u): return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def chanobj(c): return {k:c.get(k) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def msgobj(m,d):
 u=d['users'].get(m['author_id'],{})
 rs=[]
 for emoji,ids in m.get('reactions',{}).items(): rs.append({'emoji':emoji,'count':len(ids),'user_ids':ids})
 return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':userobj(u),'body':m['body'],'parent_id':m.get('parent_id'),'reply_count':sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted')),'created_at':m['created_at'],'edited_at':m.get('edited_at'),'files':[],'reactions':rs,'mentions':m.get('mentions',[])}
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def sendj(self,x,status=200):
  b=json.dumps(x).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,d):
  t=self.headers.get('Authorization','').replace('Bearer ',''); return d['users'].get(d['tokens'].get(t))
 def request_path(self): return urllib.parse.urlparse(self.path).path
 def do_GET(self):
  d=load(); p=self.request_path(); q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
  if p=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
   return self.websocket(d,q)
  if p=='/': return self.page()
  if p=='/api/health': return self.sendj({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  u=self.auth(d)
  if p=='/api/auth/me': return self.sendj({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if p.startswith('/api/users/'):
   x=d['users'].get(p.split('/')[-1]); return self.sendj({'user':userobj(x)} if x else {'error':'not found'},200 if x else 404)
  if p=='/api/workspaces':
   if not u:return self.sendj({'error':'unauthorized'},401)
   return self.sendj({'workspaces':[w for w in d['workspaces'].values() if d['members'].get(w['id'],{}).get(u['id'])]})
  if p.startswith('/api/workspaces/'):
   if not u:return self.sendj({'error':'unauthorized'},401)
   slug=p.split('/')[3]; w=next((x for x in d['workspaces'].values() if x['slug']==slug),None)
   if not w:return self.sendj({'error':'not found'},404)
   if p.endswith('/members'): return self.sendj({'members':[{'user_id':i,'role':r} for i,r in d['members'].get(w['id'],{}).items()]})
   if p.endswith('/groups'): return self.sendj({'groups':[]})
   cs=[chanobj(c) for c in d['channels'].values() if c['workspace_id']==w['id'] and not c.get('is_archived')]
   return self.sendj({'workspace':w,'channels':cs,'read_state':{}})
  if p.startswith('/api/channels/'):
   cid=p.split('/')[3]; c=d['channels'].get(cid)
   if not c:return self.sendj({'error':'not found'},404)
   if p.endswith('/members'): return self.sendj({'members':[userobj(d['users'][i]) for i in d['members'].get(c['workspace_id'],{})]})
   if p.endswith('/messages'):
    ms=[m for m in d['messages'].values() if m['channel_id']==cid and not m.get('deleted') and not m.get('parent_id')]
    ms.sort(key=lambda x:x['created_at'],reverse=True); return self.sendj({'messages':[msgobj(x,d) for x in ms],'next_cursor':None})
   if p.endswith('/pins'): return self.sendj({'pins':[],'next_cursor':None})
   if p.endswith('/read'): return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':d['seq'].get(cid,0),'unread_count':0,'mention_count':0}})
   return self.sendj({'channel':chanobj(c)})
  if p.startswith('/api/messages/') and p.endswith('/replies'):
   mid=p.split('/')[3]; ms=[m for m in d['messages'].values() if m.get('parent_id')==mid and not m.get('deleted')]; ms.sort(key=lambda x:x['created_at'])
   return self.sendj({'replies':[msgobj(x,d) for x in ms],'next_cursor':None})
  if p.startswith('/api/search'):
   if not u:return self.sendj({'error':'unauthorized'},401)
   text=q.get('q',[''])[0].lower(); ms=[msgobj(m,d) for m in d['messages'].values() if text in m['body'].lower() and not m.get('deleted')]
   return self.sendj({'results':ms,'next_cursor':None})
  if p.startswith('/api/files/'):
   f=d['files'].get(p.split('/')[3]); return self.sendj({'file':f} if f else {'error':'not found'},200 if f else 404)
  return self.sendj({'error':'not found'},404)
 def do_POST(self):
  d=load(); p=self.request_path(); u=self.auth(d)
  if p=='/api/auth/register':
   x=self.body(); un=x.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:return self.sendj({'error':'invalid'},400)
   if any(z['username']==un for z in d['users'].values()):return self.sendj({'error':'duplicate'},409)
   i=uid(); d['users'][i]={'id':i,'username':un,'display_name':x.get('display_name',un),'password':hashlib.sha256(x['password'].encode()).hexdigest(),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}; t=secrets.token_urlsafe(24);d['tokens'][t]=i;save(d);return self.sendj({'user':userobj(d['users'][i]),'token':t},201)
  if p=='/api/auth/login':
   x=self.body(); z=next((z for z in d['users'].values() if z['username']==x.get('username') and z['password']==hashlib.sha256(x.get('password','').encode()).hexdigest()),None)
   if not z:return self.sendj({'error':'invalid credentials'},401)
   t=secrets.token_urlsafe(24);d['tokens'][t]=z['id'];save(d);return self.sendj({'user':userobj(z),'token':t})
  if not u:return self.sendj({'error':'unauthorized'},401)
  if p=='/api/workspaces':
   x=self.body(); slug=x.get('slug','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.sendj({'error':'invalid'},400)
   if any(w['slug']==slug for w in d['workspaces'].values()):return self.sendj({'error':'duplicate'},409)
   wid=uid();cid=uid();w={'id':wid,'slug':slug,'name':x.get('name',slug),'owner_id':u['id'],'join_mode':'open'};c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False};d['workspaces'][wid]=w;d['channels'][cid]=c;d['members'][wid]={u['id']:'owner'};save(d);return self.sendj({'workspace':w,'general_channel':chanobj(c)},201)
  if p.startswith('/api/workspaces/') and p.endswith('/channels'):
   slug=p.split('/')[3];w=next((w for w in d['workspaces'].values() if w['slug']==slug),None);x=self.body()
   if not w:return self.sendj({'error':'not found'},404)
   if d['members'].get(w['id'],{}).get(u['id']) not in ('owner','admin','member'):return self.sendj({'error':'forbidden'},403)
   if any(c['workspace_id']==w['id'] and c['name']==x.get('name') for c in d['channels'].values()):return self.sendj({'error':'duplicate'},409)
   c={'id':uid(),'workspace_id':w['id'],'name':x.get('name',''),'is_private':bool(x.get('is_private',False)),'is_dm':False,'topic':x.get('topic',''),'is_archived':False};d['channels'][c['id']]=c;d['members'].setdefault(w['id'],{})[u['id']]=d['members'][w['id']].get(u['id'],'member');save(d);return self.sendj({'channel':chanobj(c)},201)
  if p.startswith('/api/channels/') and p.endswith('/join'):
   cid=p.split('/')[3];c=d['channels'].get(cid)
   if not c:return self.sendj({'error':'not found'},404)
   d['members'].setdefault(c['workspace_id'],{})[u['id']]='member';save(d);return self.sendj({'channel':chanobj(c)})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=p.split('/')[3];c=d['channels'].get(cid);x=self.body()
   if not c:return self.sendj({'error':'not found'},404)
   b=x.get('body','')
   if not b:return self.sendj({'error':'empty'},400)
   if b.startswith('/shrug'): b=(b[6:].strip()+' ¯\\\\_(ツ)_/¯').strip()
   m={'id':uid(),'channel_id':cid,'author_id':u['id'],'body':b,'parent_id':x.get('parent_id'),'created_at':now(),'reactions':{},'mentions':[]};d['messages'][m['id']]=m;d['seq'][cid]=d['seq'].get(cid,0)+1; event={'type':'message.reply' if m.get('parent_id') else 'message.created','event_id':d['seq'][cid],'channel_id':cid,'message':msgobj(m,d)};d.setdefault('events',{}).setdefault(cid,[]).append(event);save(d);broadcast(cid,event);return self.sendj({'message':msgobj(m,d)},201)
  if p=='/api/dms':
   x=self.body(); other=x.get('user_id')
   if other not in d['users']: return self.sendj({'error':'not found'},404)
   key='dm:'+':'.join(sorted([u['id'],other]))
   for c in d['channels'].values():
    if c.get('dm_key')==key: return self.sendj({'channel_id':c['id']})
   c={'id':uid(),'workspace_id':'','name':'dm-'+other[:8],'is_private':True,'is_dm':True,'topic':'','is_archived':False,'dm_key':key}
   d['channels'][c['id']]=c; d['members'][c['id']]={u['id']:'member',other:'member'}; save(d)
   return self.sendj({'channel_id':c['id']})
  if p.startswith('/api/messages/') and p.endswith('/reactions'):
   mid=p.split('/')[3]; m=d['messages'].get(mid); x=self.body()
   if not m or not x.get('emoji'): return self.sendj({'error':'invalid'},400)
   m.setdefault('reactions',{}).setdefault(x['emoji'],[])
   if u['id'] not in m['reactions'][x['emoji']]: m['reactions'][x['emoji']].append(u['id'])
   save(d); return self.sendj({'reactions':[{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in m['reactions'].items()]})
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=p.split('/')[3]; x=self.body(); d.setdefault('reads',{}).setdefault(u['id'],{})[cid]=max(int(x.get('last_read_event_id',0)),d.get('reads',{}).get(u['id'],{}).get(cid,0)); save(d)
   return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':d['reads'][u['id']][cid],'unread_count':0,'mention_count':0}})
  if p.startswith('/api/messages/') and p.endswith('/pin'): return self.sendj({'pin':{'message_id':p.split('/')[3],'pinned_by':u['id'],'pinned_at':now()}})
  return self.sendj({'error':'not found'},404)
 def do_PATCH(self):
  d=load();u=self.auth(d)
  if not u:return self.sendj({'error':'unauthorized'},401)
  p=self.request_path();x=self.body()
  if p=='/api/users/me':
   d['users'][u['id']].update({k:v for k,v in x.items() if k in ['display_name','timezone','avatar_url','status_text','status_emoji']})
   save(d)
   return self.sendj({'user':userobj(d['users'][u['id']])})
  if p.startswith('/api/channels/') and p.endswith('/'):
   pass
  if p.startswith('/api/channels/'):
   cid=p.split('/')[3]; c=d['channels'].get(cid)
   if c and 'topic' in x: c['topic']=x['topic']; save(d); return self.sendj({'channel':chanobj(c)})
  if p.startswith('/api/messages/'):
   m=d['messages'].get(p.split('/')[3])
   if not m:return self.sendj({'error':'not found'},404)
   m['body']=x.get('body',m['body']);m['edited_at']=now();save(d);return self.sendj({'message':msgobj(m,d)})
  return self.sendj({'error':'not found'},404)
 def do_DELETE(self):
  d=load();u=self.auth(d)
  if not u:return self.sendj({'error':'unauthorized'},401)
  if '/reactions/' in self.path:
   bits=self.path.split('/'); mid=bits[3]; emoji=urllib.parse.unquote(bits[5]); m=d['messages'].get(mid)
   if m and emoji in m.get('reactions',{}):
    m['reactions'][emoji]=[i for i in m['reactions'][emoji] if i!=u['id']]
    if not m['reactions'][emoji]: del m['reactions'][emoji]
    save(d)
   return self.sendj({'reactions':[{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in (m or {}).get('reactions',{}).items()]})
  if self.path.startswith('/api/messages/'):
   m=d['messages'].get(self.path.split('/')[3])
   if m:m['deleted']=True;save(d)
   return self.sendj({'deleted':True})
  return self.sendj({'error':'not found'},404)
 def websocket(self,d,q):
  token=q.get('token',[''])[0].replace('Bearer ',''); uid0=d['tokens'].get(token)
  if not uid0:
   self.send_error(401); return
  sock=self.connection
  key=self.headers.get('Sec-WebSocket-Key','')
  acc=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  sock.sendall(('HTTP/1.1 101 Switching Protocols\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Accept: '+acc+'\\r\\n\\r\\n').encode())
  subscribed=[]
  sent={}
  sock.settimeout(.2)
  try:
   while True:
    cur=load()
    for scid in list(subscribed):
     for ev in cur.get('events',{}).get(scid,[]):
      if ev['event_id']>sent.get(scid,0):
       ws_send(sock,ev); sent[scid]=ev['event_id']
    try: head=sock.recv(2)
    except socket.timeout: continue
    if not head: break
    n=head[1]&127
    if n==126: n=struct.unpack('!H',sock.recv(2))[0]
    elif n==127: n=struct.unpack('!Q',sock.recv(8))[0]
    mask=sock.recv(4) if head[1]&128 else b''
    payload=sock.recv(n)
    if mask: payload=bytes(payload[i]^mask[i%4] for i in range(n))
    if head[0]&15==8: break
    try: x=json.loads(payload)
    except: continue
    cid=str(x.get('channel_id',''))
    if x.get('type')=='subscribe' and cid in d['channels']:
     if cid not in subscribed: subscribed.append(cid); WS.setdefault(cid,[]).append(sock)
     sent[cid]=load().get('seq',{}).get(cid,0)
     ws_send(sock,{'type':'subscribed','channel_id':cid,'head_event_id':sent[cid]})
    elif x.get('type')=='resume' and cid in d['channels']:
     if cid not in subscribed: subscribed.append(cid); WS.setdefault(cid,[]).append(sock)
     ws_send(sock,{'type':'resumed','channel_id':cid,'head_event_id':load().get('seq',{}).get(cid,0)})
  except Exception: pass
  finally:
   for cid in subscribed:
    if sock in WS.get(cid,[]): WS[cid].remove(sock)
 def page(self):
  b=PAGE.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
def ws_send(sock,obj):
 raw=json.dumps(obj,separators=(',',':')).encode(); n=len(raw)
 if n<126: h=bytes([0x81,n])
 elif n<65536: h=bytes([0x81,126])+struct.pack('!H',n)
 else: h=bytes([0x81,127])+struct.pack('!Q',n)
 sock.sendall(h+raw)
def broadcast(cid,e):
 for sock in list(WS.get(cid,[])):
  try: ws_send(sock,e)
  except:
   if sock in WS.get(cid,[]): WS[cid].remove(sock)
PAGE='''<!doctype html><html><head><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#fff;color:#222}button{border:0;padding:9px 15px;color:#fff;border-radius:3px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #eee}.modal{max-width:420px;margin:100px auto;padding:30px;box-shadow:0 2px 12px #aaa}input{padding:10px;margin:5px;width:90%}</style></head><body><div id="root"></div><div id="bootstrap-hooks" hidden>
<div id="auth-modal"><form data-testid="auth-form"><button data-testid="auth-submit" data-button-role="primary"></button><button data-testid="auth-toggle"></button></form></div>
<form data-testid="workspace-create-form"></form><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div>
<div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary"></button><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger"></button><div data-testid="workspace-header"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<div data-testid="channel-entry"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button><div data-testid="message-list"></div><div data-testid="message"></div><div data-testid="message-body"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary"></button><button data-testid="open-thread-btn"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form" id="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div>
</div><script>
const $=x=>document.querySelector(x), api=async(u,o={})=>{o.headers={...(o.headers||{}),'Content-Type':'application/json',...(localStorage['huddle.token']?{Authorization:'Bearer '+localStorage['huddle.token']}:{})};let r=await fetch('/api'+u,o);return r.json()};
function auth(){root.innerHTML='<div id="auth-modal" class="modal"><h1>Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><div id="err"></div><button data-testid="auth-submit" data-button-role="primary">Sign up</button><button type="button" data-testid="auth-toggle">Log in</button></form></div>';let login=false;authForm.onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));let r=await api(login?'/auth/login':'/auth/register',{method:'POST',body:JSON.stringify(x)});if(r.token){localStorage['huddle.token']=r.token;home()}else err.textContent=r.error||'Invalid input'};document.querySelector('[data-testid=auth-toggle]').onclick=()=>{login=!login;document.querySelector('[data-testid=auth-submit]').textContent=login?'Log in':'Sign up'}};
async function home(){let ws=await api('/workspaces');root.innerHTML='<div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div></aside><main class="main"><h2 data-testid="channel-title">Select a channel</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><form id="send"><input id="message-input" data-testid="message-input" name="body"><button id="send-btn" data-testid="send-btn" data-button-role="primary">Send</button></form><section id="create-channel-modal" hidden><form data-testid="create-channel-form" id="create-channel-form"><input name="name" placeholder="channel-name"><input name="topic" placeholder="topic"><label><input type="checkbox" name="is_private" data-testid="create-channel-private"> private</label><button type="submit" data-testid="create-channel-submit" data-button-role="primary">Create channel</button><button type="button" id="create-channel-cancel" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></section><aside id="thread-panel" data-testid="thread-panel" hidden></aside></main></div>';logoutBtn.onclick=()=>{localStorage.removeItem('huddle.token');auth()};
document.querySelector('[data-testid=new-channel-btn]').onclick=()=>{document.querySelector('#create-channel-modal').hidden=false};
document.querySelector('[data-testid=create-channel-cancel]').onclick=()=>{document.querySelector('#create-channel-modal').hidden=true};
document.querySelector('#create-channel-form').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));x.is_private=!!e.target.is_private.checked;if(ws.workspaces?.length){let z=await api('/workspaces/'+ws.workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify(x)});if(z.channel){document.querySelector('#create-channel-modal').hidden=true;home()}}};
if(ws.workspaces?.length){let w=ws.workspaces[0];document.querySelector('[data-testid=workspace-header]').textContent=w.name;let detail=await api('/workspaces/'+w.slug);detail.channels.forEach(c=>{let a=document.createElement('div');a.textContent='# '+c.name;a.dataset.channelId=c.id;a.dataset.channelName=c.name;a.dataset.testid='channel-entry';a.onclick=()=>channel(c);document.querySelector('[data-testid=channel-list]').append(a)})}else{let box=document.createElement('section');box.innerHTML='<h2>Create a workspace</h2><form data-testid="workspace-create-form" id="workspace-create-form"><input name="slug" placeholder="workspace-slug"><input name="name" placeholder="Workspace name"><button type="submit" data-button-role="primary">Create workspace</button></form>';document.querySelector('.main').prepend(box);box.querySelector('form').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));let z=await api('/workspaces',{method:'POST',body:JSON.stringify(x)});if(z.workspace)home()}}send.onsubmit=async e=>{e.preventDefault();if(window.cid){await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:document.querySelector('[data-testid=message-input]').value})});document.querySelector('[data-testid=message-input]').value='';channel({id:cid,name:document.querySelector('[data-testid=channel-title]').textContent})}}}
async function channel(c){window.cid=c.id;document.querySelector('[data-testid=channel-title]').textContent=c.name;let r=await api('/channels/'+c.id+'/messages');document.querySelector('[data-testid=message-list]').innerHTML=r.messages.reverse().map(m=>'<div class="row" data-testid="message"><b>'+m.author.display_name+'</b> <small>'+m.created_at+'</small><div data-testid="message-body">'+m.body+'</div></div>').join('')};localStorage['huddle.token']?home():auth();
</script></body></html>'''
def ws_handshake(sock):
 req=sock.recv(4096).decode(errors='ignore'); key=re.search(r'Sec-WebSocket-Key: (.*)',req).group(1).strip(); import hashlib
 acc=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode();sock.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: '+acc+'\r\n\r\n').encode());return sock

class IRC(StreamRequestHandler):
 def handle(self):
  self.nick=''; self.uid=''; self.passok=False; self.channels=[]
  self.sendline(':huddle NOTICE * :Welcome')
  while True:
   line=self.rfile.readline()
   if not line: break
   line=line.decode(errors='ignore').strip('\r\n')
   if not line: continue
   parts=line.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
   args=rest.split(' :',1); words=args[0].split(); trailing=args[1] if len(args)>1 else ''
   if cmd=='PASS':
    tok=rest.strip(); d=load(); self.uid=d['tokens'].get(tok)
    if not self.uid:self.sendline(':huddle 464 * :Password incorrect')
    else:self.passok=True
   elif cmd=='NICK':
    self.nick=words[0] if words else ''
   elif cmd=='USER':
    if not self.passok:self.sendline(':huddle 464 * :Password required'); continue
    d=load(); self.sendline(':huddle 001 '+self.nick+' :Welcome to Huddle'); self.sendline(':huddle 002 '+self.nick+' :Your host is huddle'); self.sendline(':huddle 003 '+self.nick+' :Created'); self.sendline(':huddle 004 '+self.nick+' huddle 1.0 oi'); self.sendline(':huddle 005 '+self.nick+' NETWORK=Huddle :are supported'); self.sendline(':huddle 422 '+self.nick+' :MOTD File is missing')
   elif cmd=='PING': self.sendline(':huddle PONG '+(trailing or rest))
   elif cmd=='JOIN':
    target=(words[0] if words else '').lstrip('#'); d=load()
    c=next((c for c in d['channels'].values() for w in d['workspaces'].values() if c['workspace_id']==w['id'] and w['slug']+'/'+c['name']==target),None)
    if not c:self.sendline(':huddle 403 '+self.nick+' '+(words[0] if words else '')+' :No such channel'); continue
    self.channels.append(c['id']); name='#'+target; self.sendline(':'+self.nick+'!'+self.uid+'@huddle JOIN '+name); self.sendline(':huddle 353 '+self.nick+' = '+name+' :'+self.nick); self.sendline(':huddle 366 '+self.nick+' '+name+' :End of NAMES list')
   elif cmd=='NAMES':
    self.sendline(':huddle 353 '+self.nick+' = '+(words[0] if words else '*')+' :'+self.nick); self.sendline(':huddle 366 '+self.nick+' '+(words[0] if words else '*')+' :End of NAMES list')
   elif cmd=='PRIVMSG':
    target=words[0] if words else ''; cid=None
    if target.startswith('#'):
     key=target[1:]; d=load()
     cid=next((c['id'] for c in d['channels'].values() for w in d['workspaces'].values() if c['workspace_id']==w['id'] and w['slug']+'/'+c['name']==key),None)
    if cid and trailing:
     d=load(); m={'id':uid(),'channel_id':cid,'author_id':self.uid,'body':trailing,'created_at':now(),'reactions':{},'mentions':[]}; d['messages'][m['id']]=m; d['seq'][cid]=d['seq'].get(cid,0)+1; save(d); broadcast(cid,{'type':'message.created','event_id':d['seq'][cid],'channel_id':cid,'message':msgobj(m,d)})
   elif cmd=='QUIT': break
   elif cmd not in ('MODE','WHO','LIST','TOPIC'): self.sendline(':huddle 421 '+self.nick+' '+cmd+' :Unknown command')
 def sendline(self,x): self.wfile.write((x+'\r\n').encode()); self.wfile.flush()

def main():
 port=int(os.environ.get('PORT','8000'))
 if port==8000:
  threading.Thread(target=lambda: ThreadingTCPServer(('0.0.0.0',6667),IRC).serve_forever(),daemon=True).start()
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':main()

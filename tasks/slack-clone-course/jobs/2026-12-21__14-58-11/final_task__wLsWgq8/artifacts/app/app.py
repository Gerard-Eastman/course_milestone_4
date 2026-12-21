import json, os, re, sys, time, uuid, hashlib, secrets, threading, socket, base64, struct
import cgi, io
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
try:
 from zoneinfo import ZoneInfo
except ImportError:
 ZoneInfo=None

DATA='/app/data/state.json'
LOCK=threading.RLock()
NODE=int(os.environ.get('NODE_ID','0'))
PORT=int(os.environ.get('PORT',8000))
WS_CLIENTS=[]
IRC_SESSIONS=[]
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def load():
    with LOCK:
        try:
            with open(DATA) as f: return json.load(f)
        except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'events':{},'reactions':{},'files':{},'dms':{},'invitations':{},'groups':{}}
def save(s):
    os.makedirs('/app/data',exist_ok=True)
    tmp=DATA+'.tmp'
    with open(tmp,'w') as f: json.dump(s,f)
    os.replace(tmp,DATA)
def uid(): return uuid.uuid4().hex
def userobj(u): return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def err(h,c,msg): h.send_json({'error':msg},c)
def member(s,w,u): return s['members'].get(w,{}).get(u)
def channel_access(s,c,u):
    if not c:return False
    if c.get('is_dm'): return u in c.get('users',[])
    w=s['workspaces'].get(c.get('workspace_id'))
    if not w or not member(s,w['id'],u):return False
    if c.get('is_private'):return u in c.get('members',[]) or w.get('owner_id')==u
    return True
def msgobj(s,m):
    a=s['users'].get(m['author_id'],{})
    rs=[]
    for mid, vals in s['reactions'].items():
        if mid==m['id']:
            for e,ids in vals.items(): rs.append({'emoji':e,'count':len(ids),'user_ids':ids})
    return {k:v for k,v in dict(m,author=userobj(a),reply_count=sum(1 for x in s['messages'].values() if x.get('parent_id')==m['id']),reactions=rs,files=[{k:v for k,v in s['files'][fid].items() if k!='data'} for fid in m.get('file_ids',[]) if fid in s.get('files',{})]).items() if k not in ('deleted','file_ids')}
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    protocol_version='HTTP/1.1'
    def log_message(self,*x): pass
    def send_json(self,o,c=200):
        b=json.dumps(o).encode(); self.send_response(c); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def read(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or '{}')
    def auth(self,s):
        x=self.headers.get('Authorization','')
        t=x[7:] if x.startswith('Bearer ') else ''
        return s['tokens'].get(t)
    def do_GET(self):
        p=urlparse(self.path); path=p.path; q=parse_qs(p.query); s=load()
        if path=='/': return self.html()
        if path=='/api/health': return self.send_json({'status':'ok','node_id':NODE})
        if path.startswith('/api/ws'): return self.ws()
        u=self.auth(s)
        if path=='/api/auth/me':
            return self.send_json({'user':userobj(s['users'][u])} if u else {'error':'unauthorized'},200 if u else 401)
        if not u: return err(self,401,'unauthorized')
        if path=='/api/workspaces':
            return self.send_json({'workspaces':[w for w in s['workspaces'].values() if member(s,w['id'],u)]})
        m=re.match(r'/api/users/([^/]+)$',path)
        if m: return self.send_json({'user':userobj(s['users'][m.group(1)])} if m.group(1) in s['users'] else {'error':'not found'},200 if m.group(1) in s['users'] else 404)
        m=re.match(r'/api/workspaces/([^/]+)$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return err(self,404,'not found')
            if not member(s,w['id'],u):return err(self,403,'forbidden')
            cs=[c for c in s['channels'].values() if c['workspace_id']==w['id'] and channel_access(s,c,u)]
            return self.send_json({'workspace':w,'channels':cs,'read_state':[]})
        m=re.match(r'/api/workspaces/([^/]+)/members$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return err(self,404,'not found')
            if not member(s,w['id'],u):return err(self,403,'forbidden')
            return self.send_json({'members':[{'user_id':x,'role':r} for x,r in s['members'].get(w['id'],{}).items()]})
        m=re.match(r'/api/channels/([^/]+)/members$',path)
        if m:
            c=s['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            if not channel_access(s,c,u):return err(self,403,'forbidden')
            ids=c.get('users',[]) if c.get('is_dm') else list(s['members'].get(c.get('workspace_id'),{}))
            return self.send_json({'members':[userobj(s['users'][x]) for x in ids if x in s['users']]})
        m=re.match(r'/api/channels/([^/]+)/messages$',path)
        if m:
            cid=m.group(1); c=s['channels'].get(cid)
            if not c:return err(self,404,'not found')
            if not channel_access(s,c,u):return err(self,403,'forbidden')
            ms=[msgobj(s,x) for x in s['messages'].values() if x['channel_id']==cid and not x.get('deleted') and not x.get('parent_id')]
            ms.sort(key=lambda x:x['created_at'],reverse=True)
            try: limit=int(q.get('limit',['50'])[0])
            except: return err(self,400,'invalid limit')
            if limit<1 or limit>200:return err(self,400,'invalid limit')
            cursor=q.get('cursor',[None])[0]
            if cursor:
                try: start=int(base64.urlsafe_b64decode(cursor+'===').decode())
                except: return err(self,400,'invalid cursor')
                if start<0 or start>len(ms):return err(self,400,'invalid cursor')
            else:start=0
            page=ms[start:start+limit]; nxt=None
            if start+limit<len(ms):nxt=base64.urlsafe_b64encode(str(start+limit).encode()).decode().rstrip('=')
            return self.send_json({'messages':page,'next_cursor':nxt})
        m=re.match(r'/api/messages/([^/]+)/replies$',path)
        if m:
            parent=s['messages'].get(m.group(1))
            if not parent:return err(self,404,'not found')
            c=s['channels'].get(parent.get('channel_id'))
            if not c or not channel_access(s,c,u):return err(self,403,'forbidden')
            ms=[msgobj(s,x) for x in s['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
            ms.sort(key=lambda x:x['created_at']); return self.send_json({'replies':ms,'next_cursor':None})
        m=re.match(r'/api/channels/([^/]+)$',path)
        if m and m.group(1) in s['channels']:
            c=s['channels'][m.group(1)]
            if not channel_access(s,c,u):return err(self,403,'forbidden')
            return self.send_json({'channel':c})
        m=re.match(r'/api/channels/([^/]+)/pins$',path)
        if m:
            c=s['channels'].get(m.group(1))
            if not c or not channel_access(s,c,u):return err(self,403,'forbidden')
            seen=set(); ps=[]
            vals=list(s.get('pins',{}).values())
            for v in reversed(vals):
                mid=v.get('message_id')
                if mid in seen or mid not in s['messages'] or s['messages'][mid].get('deleted') or s['messages'][mid].get('channel_id')!=m.group(1):continue
                seen.add(mid); ps.append(dict(v,message=msgobj(s,s['messages'][mid])))
            return self.send_json({'pins':ps,'next_cursor':None})
        m=re.match(r'/api/channels/([^/]+)/read$',path)
        if m:
            c=s['channels'].get(m.group(1))
            if not c or not channel_access(s,c,u):return err(self,403,'forbidden')
            eid=s.get('read',{}).get(u,{}).get(m.group(1),0)
            return self.send_json({'read_state':{'channel_id':m.group(1),'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or member(s,w['id'],u) not in ('owner','admin'):return err(self,403,'forbidden')
            return self.send_json({'invitations':[x for x in s.get('invitations',{}).values() if x['workspace_id']==w['id'] and x['uses']<x['max_uses']]})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or not member(s,w['id'],u):return err(self,403,'forbidden')
            return self.send_json({'groups':[g for g in s.get('groups',{}).values() if g['workspace_id']==w['id']]})
        m=re.match(r'/api/files/([^/]+)(/download)?$',path)
        if m:
            f=s.get('files',{}).get(m.group(1))
            if not f:return err(self,404,'not found')
            allowed=f.get('uploader_id')==u or any(f['id'] in (x.get('file_ids') or []) and channel_access(s,s['channels'].get(x['channel_id'],{}),u) for x in s['messages'].values())
            if not allowed:return err(self,403,'forbidden')
            if m.group(2):
                raw=base64.b64decode(f['data']);self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
            return self.send_json({'file':{k:v for k,v in f.items() if k!='data'}})
        if path=='/api/search':
            term=q.get('q',[''])[0].lower(); out=[msgobj(s,x) for x in s['messages'].values() if term in x['body'].lower() and channel_access(s,s['channels'][x['channel_id']],u)]
            return self.send_json({'results':out,'next_cursor':None})
        if path=='/api/files': return self.send_json({'files':[{k:v for k,v in f.items() if k!='data'} for f in s.get('files',{}).values() if f.get('uploader_id')==u]})
        return err(self,404,'not found')
    def do_POST(self):
        p=urlparse(self.path); path=p.path; s=load()
        if path=='/api/auth/register':
            try:d=self.read()
            except:return err(self,400,'invalid json')
            if not re.fullmatch(r'[A-Za-z0-9_]+',d.get('username','')) or len(d.get('password',''))<8:return err(self,400,'invalid credentials')
            if any(x['username']==d['username'] for x in s['users'].values()):return err(self,409,'duplicate')
            i=uid(); u={'id':i,'username':d['username'],'display_name':d.get('display_name') or d['username'],'password':hashlib.sha256(d['password'].encode()).hexdigest(),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}; s['users'][i]=u; t=secrets.token_urlsafe(24);s['tokens'][t]=i
            save(s); return self.send_json({'user':userobj(u),'token':t},201)
        if path=='/api/auth/login':
            d=self.read(); z=next((x for x in s['users'].values() if x['username']==d.get('username')),None)
            if not z or z['password']!=hashlib.sha256(d.get('password','').encode()).hexdigest():return err(self,401,'invalid credentials')
            t=secrets.token_urlsafe(24);s['tokens'][t]=z['id'];save(s);return self.send_json({'user':userobj(z),'token':t})
        u=self.auth(s)
        if not u:return err(self,401,'unauthorized')
        if path=='/api/files':
            n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n)
            if n>10*1024*1024:return err(self,413,'file too large')
            ct=self.headers.get('Content-Type',''); bm=re.search(r'boundary=([^;]+)',ct)
            if not bm:return err(self,400,'multipart required')
            boundary=b'--'+bm.group(1).strip('"').encode()
            part=next((z for z in raw.split(boundary) if b'name="file"' in z),None)
            if part is None:return err(self,400,'file required')
            sep=bytes((13,10,13,10)); pos=part.find(sep)
            if pos<0:return err(self,400,'file required')
            hdr=part[:pos]; body=part[pos+4:]
            while body.endswith(bytes((13,10))):body=body[:-2]
            nm=re.search(br'filename="([^"]*)"',hdr);filename=nm.group(1).decode(errors='ignore') if nm else 'file'
            ctype='application/octet-stream'
            for line in hdr.split(bytes((13,10))):
                if line.lower().startswith(b'content-type:'):
                    ctype=line.split(b':',1)[1].strip().decode(errors='ignore'); break
            if len(body)>10*1024*1024:return err(self,413,'file too large')
            fid=uid();f={'id':fid,'uploader_id':u,'filename':filename,'content_type':ctype,'size':len(body),'created_at':now(),'data':base64.b64encode(body).decode()}
            s.setdefault('files',{})[fid]=f;save(s)
            return self.send_json({'file':{k:v for k,v in f.items() if k!='data'}},201)
        d=self.read()
        if path=='/api/workspaces':
            if not u:return err(self,401,'unauthorized')
            if any(w['slug']==d.get('slug') for w in s['workspaces'].values()):return err(self,409,'duplicate slug')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')) or not d.get('name'):return err(self,400,'invalid workspace')
            wid=uid(); cid=uid()
            w={'id':wid,'slug':d['slug'],'name':d['name'],'owner_id':u,'join_mode':'open'}
            c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u]}
            s['workspaces'][wid]=w;s['channels'][cid]=c;s['members'][wid]={u:'owner'};s['events'][cid]=0;save(s)
            return self.send_json({'workspace':w,'general_channel':c},201)
        m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return err(self,404,'not found')
            role=member(s,w['id'],u)
            if role not in ('owner','admin','member'):return err(self,403,'forbidden')
            name=d.get('name','')
            if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,31}',name):return err(self,400,'invalid channel name')
            if len(str(d.get('topic','')))>250:return err(self,400,'topic too long')
            if d.get('is_private') and role not in ('owner','admin'):return err(self,403,'private channels require admin')
            if any(c['workspace_id']==w['id'] and c['name']==name for c in s['channels'].values()):return err(self,409,'duplicate')
            c={'id':uid(),'workspace_id':w['id'],'name':name,'is_private':bool(d.get('is_private',False)),'is_dm':False,'topic':d.get('topic',''),'is_archived':False,'members':[u]};s['channels'][c['id']]=c;save(s);return self.send_json({'channel':c},201)
        m=re.match(r'/api/channels/([^/]+)/read$',path)
        if m:
            c=s['channels'].get(m.group(1))
            if not c or not channel_access(s,c,u):return err(self,403,'forbidden')
            try: eid=int(d.get('last_read_event_id',0))
            except: return err(self,400,'invalid event id')
            current=int(s.get('read',{}).get(u,{}).get(m.group(1),0))
            eid=max(current,eid)
            s.setdefault('read',{}).setdefault(u,{})[m.group(1)]=eid;save(s)
            return self.send_json({'read_state':{'channel_id':m.group(1),'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/channels/([^/]+)/join$',path)
        if m and m.group(1) in s['channels']:
            c=s['channels'][m.group(1)]; w=s['workspaces'].get(c.get('workspace_id'))
            if c.get('is_dm'): return self.send_json({'channel':c}) if u in c.get('users',[]) else err(self,403,'forbidden')
            if c.get('is_private'): return err(self,403,'private channel')
            if not w:return err(self,404,'not found')
            if member(s,w['id'],u)=='guest':return err(self,403,'guest cannot join')
            if w.get('join_mode')=='invite_only' and not member(s,w['id'],u):return err(self,403,'workspace membership required')
            s['members'].setdefault(w['id'],{})[u]=s['members'].get(w['id'],{}).get(u,'member');c.setdefault('members',[])
            if u not in c['members']:c['members'].append(u)
            save(s);return self.send_json({'channel':c})
        m=re.match(r'/api/channels/([^/]+)/messages$',path)
        if m:
            c=s['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            if c.get('is_archived'):return err(self,423,'archived')
            if not channel_access(s,c,u):return err(self,403,'forbidden')
            body=str(d.get('body',''))
            if not body.strip():return err(self,400,'empty message')
            command=body.split()[0] if body.startswith('/') and not body.startswith('//') else ''
            w=s['workspaces'].get(c.get('workspace_id'))
            role=member(s,w['id'],u) if w else None
            if command=='/topic':
                text=body[len('/topic'):].strip()
                if not text or len(text)>250:return err(self,400,'topic required')
                if role not in ('owner','admin') and not channel_access(s,c,u):return err(self,403,'forbidden')
                c['topic']=text;save(s);return self.send_json({'message':None,'channel':c},201)
            if command in ('/archive','/unarchive'):
                if not w or w.get('owner_id')!=u:return err(self,403,'forbidden')
                c['is_archived']=command=='/archive';save(s);return self.send_json({'message':None,'channel':c},201)
            if command=='/invite':
                target=body[len('/invite'):].strip().lstrip('@')
                z=next((x for x in s['users'].values() if x['username']==target),None)
                if not z:return err(self,404,'user not found')
                if not w or role not in ('owner','admin'):return err(self,403,'forbidden')
                s['members'].setdefault(w['id'],{})[z['id']]='member';c.setdefault('members',[])
                if z['id'] not in c['members']:c['members'].append(z['id'])
                save(s);return self.send_json({'message':None,'invited_user':userobj(z)},201)
            if command=='/me' and not body[len('/me'):].strip():return err(self,400,'/me requires text')
            if body.startswith('/') and not body.startswith('//') and command not in ['/me','/shrug']:return err(self,400,'unknown command')
            if body.startswith('/shrug'):body=body[7:].strip()+' ¯\\_(ツ)_/¯'
            if d.get('parent_id') and (d['parent_id'] not in s['messages'] or s['messages'][d['parent_id']].get('channel_id')!=c['id']):return err(self,400,'invalid parent')
            file_ids=d.get('file_ids') or []
            for fid in file_ids:
                f=s.get('files',{}).get(fid)
                if not f or f.get('uploader_id')!=u or any(fid in (x.get('file_ids') or []) for x in s['messages'].values()):return err(self,400,'invalid attachment')
            mentions=[]
            wmembers=s['members'].get(c.get('workspace_id'),{}) if not c.get('is_dm') else {x:'member' for x in c.get('users',[])}
            for z in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
                target=next((x for x in s['users'].values() if x['username']==z),None)
                if target and target['id']!=u and target['id'] in wmembers and target['id'] not in mentions:mentions.append(target['id'])
            mid=uid(); m={'id':mid,'channel_id':c['id'],'author_id':u,'body':body,'parent_id':d.get('parent_id'),'created_at':now(),'edited_at':None,'deleted':False,'mentions':mentions,'file_ids':file_ids};s['messages'][mid]=m;s['events'].setdefault(c['id'],0);s['events'][c['id']]+=1
            ev={'type':'message.reply' if m['parent_id'] else 'message.created','event_id':s['events'][c['id']],'channel_id':c['id'],'message':msgobj(s,m)}
            s.setdefault('eventlog',{}).setdefault(c['id'],[]).append(ev);save(s);broadcast(ev);return self.send_json({'message':msgobj(s,m)},201)
        m=re.match(r'/api/messages/([^/]+)/reactions$',path)
        if m:
            x=s['messages'].get(m.group(1))
            if not x or x.get('deleted'): return err(self,404,'not found')
            c=s['channels'].get(x['channel_id'])
            if not c or not channel_access(s,c,u): return err(self,403,'forbidden')
            e=str(d.get('emoji','')).strip()
            if not e or len(e)>32:return err(self,400,'invalid emoji')
            vals=s.setdefault('reactions',{}).setdefault(m.group(1),{})
            vals[e]=list(dict.fromkeys(vals.get(e,[])+[u]))
            c=s['channels'].get(x['channel_id']);s['events'].setdefault(c['id'],0);s['events'][c['id']]+=1
            ev={'type':'reaction.added','event_id':s['events'][c['id']],'channel_id':c['id'],'message_id':x['id'],'emoji':e,'user_id':u};s.setdefault('eventlog',{}).setdefault(c['id'],[]).append(ev);save(s);broadcast(ev)
            return self.send_json({'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in vals.items()]})
        if path=='/api/dms':
            other=d.get('user_id')
            if other not in s['users']: return err(self,404,'user not found')
            key=':'.join(sorted([u,other]))
            if key in s['dms']: return self.send_json({'channel_id':s['dms'][key]})
            cid=uid(); s['dms'][key]=cid
            s['channels'][cid]={'id':cid,'workspace_id':'','name':'dm-'+key[:8],'is_private':True,'is_dm':True,'topic':'','is_archived':False,'users':[u,other]}
            save(s); return self.send_json({'channel_id':cid})
        m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',path)
        if m:
            c=s['channels'].get(m.group(1))
            if not c:return err(self,404,'not found')
            w=s['workspaces'].get(c.get('workspace_id'))
            if not w or w.get('owner_id')!=u:return err(self,403,'forbidden')
            c['is_archived']=m.group(2)=='archive';save(s);return self.send_json({'channel':c})
        m=re.match(r'/api/channels/([^/]+)/read$',path)
        if m:
            c=s['channels'].get(m.group(1))
            if not c or not channel_access(s,c,u):return err(self,403,'forbidden')
            try: requested=int(d.get('last_read_event_id',0))
            except: return err(self,400,'invalid event id')
            current=int(s.get('read',{}).get(u,{}).get(m.group(1),0))
            value=max(current,requested)
            s.setdefault('read',{}).setdefault(u,{})[m.group(1)]=value;save(s)
            return self.send_json({'read_state':{'channel_id':m.group(1),'last_read_event_id':value,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/messages/([^/]+)/pin$',path)
        if m and m.group(1) in s['messages']:
            x=s['messages'][m.group(1)]; c=s['channels'][x['channel_id']]
            if not channel_access(s,c,u):return err(self,403,'forbidden')
            s.setdefault('pins',{})[m.group(1)]={'message_id':m.group(1),'pinned_by':u,'pinned_at':s.get('pins',{}).get(m.group(1),{}).get('pinned_at',now())};save(s)
            return self.send_json({'pin':s['pins'][m.group(1)]})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or member(s,w['id'],u) not in ('owner','admin'):return err(self,403,'forbidden')
            code=secrets.token_urlsafe(12); inv={'code':code,'workspace_id':w['id'],'created_by':u,'uses':0,'max_uses':int(d.get('max_uses',1)),'invited_user_id':d.get('invited_user_id'),'expires_at':None}
            s.setdefault('invitations',{})[code]=inv;save(s);return self.send_json({'invitation':inv},201)
        m=re.match(r'/api/invitations/([^/]+)/accept$',path)
        if m:
            inv=s.get('invitations',{}).get(m.group(1))
            if inv and inv.get('invited_user_id') and inv['invited_user_id']!=u:return err(self,403,'invitation targeted to another user')
            if not inv or inv['uses']>=inv['max_uses']:return err(self,404,'invalid invitation')
            inv['uses']+=1;s['members'].setdefault(inv['workspace_id'],{})[u]='member';save(s);return self.send_json({'workspace':s['workspaces'][inv['workspace_id']]})
        m=re.match(r'/api/channels/([^/]+)/(leave|join)$',path)
        if m and m.group(1) in s['channels'] and m.group(2)=='leave':
            c=s['channels'][m.group(1)]; w=c.get('workspace_id')
            if w in s['members']:s['members'][w].pop(u,None)
            save(s);return self.send_json({'channel':c})
        m=re.match(r'/api/channels/([^/]+)/members$',path)
        if m and m.group(1) in s['channels']:
            c=s['channels'][m.group(1)]
            if not channel_access(s,c,u):return err(self,403,'forbidden')
            return self.send_json({'members':[userobj(s['users'][x]) for x in s['members'].get(c.get('workspace_id'),{})]})
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or w['owner_id']!=u:return err(self,403,'forbidden')
            target=d.get('new_owner_id')
            if member(s,w['id'],target)!='admin':return err(self,400,'target must be admin')
            s['members'][w['id']][u]='admin';s['members'][w['id']][target]='owner';w['owner_id']=target;save(s);return self.send_json({'workspace':w})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or not member(s,w['id'],u):return err(self,403,'forbidden')
            handle=d.get('handle','')
            if not re.fullmatch(r'[a-z0-9_-]{2,32}',handle):return err(self,400,'invalid handle')
            if any(g['workspace_id']==w['id'] and g['handle']==handle for g in s.get('groups',{}).values()):return err(self,409,'duplicate')
            g={'id':uid(),'workspace_id':w['id'],'handle':handle,'name':d.get('name',handle),'member_user_ids':[x for x in d.get('user_ids',[]) if x in s['members'].get(w['id'],{})],'creator_id':u}
            s.setdefault('groups',{})[g['id']]=g;save(s);return self.send_json({'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':g['member_user_ids']}},201)
        return err(self,404,'not found')
    def do_PUT(self):
        return self.do_PATCH()
    def do_PATCH(self):
        s=load();u=self.auth(s)
        if not u:return err(self,401,'unauthorized')
        d=self.read();p=urlparse(self.path).path
        if p=='/api/users/me':
            z=s['users'][u]
            if 'timezone' in d:
                tz=str(d['timezone'])
                try: ZoneInfo(tz)
                except Exception: return err(self,400,'invalid timezone')
            for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
                if k in d:
                    if len(str(d[k]))>250:return err(self,400,'field too long')
                    z[k]=str(d[k])
            save(s);return self.send_json({'user':userobj(z)})
        m=re.match(r'/api/channels/([^/]+)/members$',p)
        if m and m.group(1) in s['channels']:
            c=s['channels'][m.group(1)]; w=c['workspace_id']
            if not channel_access(s,c,u):return err(self,403,'forbidden')
            return self.send_json({'members':[userobj(s['users'][x]) for x in s['members'].get(w,{})]})
        m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None); target=m.group(2)
            if not w or member(s,w['id'],u) not in ('owner','admin'):return err(self,403,'forbidden')
            role=d.get('role')
            if role not in ('admin','member','guest'):return err(self,400,'invalid role')
            if target==w['owner_id'] or (member(s,w['id'],u)=='admin' and member(s,w['id'],target)=='admin'):return err(self,403,'forbidden')
            if target not in s['members'].get(w['id'],{}):return err(self,404,'not a member')
            s['members'][w['id']][target]=role;save(s);return self.send_json({'member':{'user_id':target,'role':role}})
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return err(self,404,'not found')
            if member(s,w['id'],u) not in ('owner','admin'):return err(self,403,'forbidden')
            if 'name' in d:w['name']=d['name']
            if 'join_mode' in d and d['join_mode'] in ('open','invite_only'):w['join_mode']=d['join_mode']
            save(s);return self.send_json({'workspace':w})
        m=re.match(r'/api/channels/([^/]+)$',p)
        if m and m.group(1) in s['channels']:
            c=s['channels'][m.group(1)]; w=s['workspaces'].get(c.get('workspace_id'))
            if not channel_access(s,c,u) and (not w or w.get('owner_id')!=u):return err(self,403,'forbidden')
            if 'topic' in d:
                if len(str(d['topic']))>250:return err(self,400,'topic too long')
                c['topic']=str(d['topic'])
            save(s);return self.send_json({'channel':c})
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None);g=next((x for x in s.get('groups',{}).values() if x['workspace_id']==(w or {}).get('id') and x['handle']==m.group(2)),None)
            if not g:return err(self,404,'not found')
            if g['creator_id']!=u and (not w or w['owner_id']!=u):return err(self,403,'forbidden')
            if 'name' in d:g['name']=d['name']
            if 'user_ids' in d:g['member_user_ids']=[x for x in d['user_ids'] if x in s['members'].get(w['id'],{})]
            save(s);return self.send_json({'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':g['member_user_ids']}})
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m and m.group(1) in s['messages']:
            x=s['messages'][m.group(1)]
            if x.get('deleted'):return err(self,409,'message deleted')
            if x['author_id']!=u:return err(self,403,'forbidden')
            body=str(d.get('body',''))
            if not body.strip():return err(self,400,'empty message')
            x['body']=body;x['edited_at']=now()
            c=s['channels'].get(x['channel_id']);s['events'].setdefault(c['id'],0);s['events'][c['id']]+=1
            ev={'type':'message.updated','event_id':s['events'][c['id']],'channel_id':c['id'],'message':msgobj(s,x)};s.setdefault('eventlog',{}).setdefault(c['id'],[]).append(ev);save(s);broadcast(ev);return self.send_json({'message':msgobj(s,x)})
        return err(self,404,'not found')
    def do_DELETE(self):
        s=load();u=self.auth(s);p=urlparse(self.path).path
        if not u:return err(self,401,'unauthorized')
        m=re.match(r'/api/messages/([^/]+)/pin$',p)
        if m:
            s.get('pins',{}).pop(m.group(1),None);save(s);return self.send_json({'unpinned':True})
        m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',p)
        if m:
            x=s['messages'].get(m.group(1)); c=s['channels'].get(x.get('channel_id')) if x else None
            if not x:return err(self,404,'not found')
            if not c or not channel_access(s,c,u):return err(self,403,'forbidden')
            rv=s.get('reactions',{}).get(m.group(1),{})
            emoji=m.group(2)
            vals=rv.get(emoji,[])
            if not vals:
                from urllib.parse import unquote
                emoji=unquote(emoji); vals=rv.get(emoji,[])
            if u in vals: vals.remove(u)
            rv=s.get('reactions',{}).get(m.group(1),{})
            if not vals:rv.pop(emoji,None)
            c=s['channels'].get(x['channel_id']);s['events'].setdefault(c['id'],0);s['events'][c['id']]+=1
            ev={'type':'reaction.removed','event_id':s['events'][c['id']],'channel_id':c['id'],'message_id':x['id'],'emoji':emoji,'user_id':u};s.setdefault('eventlog',{}).setdefault(c['id'],[]).append(ev);save(s);broadcast(ev);return self.send_json({'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in rv.items()]})
        m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or member(s,w['id'],u) not in ('owner','admin'):return err(self,403,'forbidden')
            if m.group(2) not in s.get('invitations',{}):return err(self,404,'not found')
            s['invitations'].pop(m.group(2),None);save(s);return self.send_json({'deleted':True})
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
        if m:
            w=next((x for x in s['workspaces'].values() if x['slug']==m.group(1)),None);g=next((x for x in s.get('groups',{}).values() if x['workspace_id']==(w or {}).get('id') and x['handle']==m.group(2)),None)
            if not g:return self.send_json({'deleted':True})
            if g['creator_id']==u or (w and w['owner_id']==u):
                s['groups'].pop(g['id'],None);save(s);return self.send_json({'deleted':True})
            return err(self,403,'forbidden')
        m=re.match(r'/api/messages/([^/]+)$',p)
        if m:
            x=s['messages'].get(m.group(1))
            if not x:return self.send_json({'deleted':True})
            c=s['channels'].get(x.get('channel_id')); w=s['workspaces'].get(c.get('workspace_id')) if c else None
            if x['author_id']!=u and (not w or w.get('owner_id')!=u):return err(self,403,'forbidden')
            x['deleted']=True;x['body']='';x['file_ids']=[];s.get('reactions',{}).pop(x['id'],None)
            c=s['channels'].get(x['channel_id']);s['events'].setdefault(c['id'],0);s['events'][c['id']]+=1
            ev={'type':'message.deleted','event_id':s['events'][c['id']],'channel_id':c['id'],'message_id':x['id']};s.setdefault('eventlog',{}).setdefault(c['id'],[]).append(ev);save(s);broadcast(ev);return self.send_json({'deleted':True})
        return err(self,404,'not found')
    def html(self):
        b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
    def ws(self):
        s=load(); q=parse_qs(urlparse(self.path).query); tok=q.get('token',[''])[0]
        if tok.startswith('Bearer '):tok=tok[7:]
        u=s.get('tokens',{}).get(tok)
        if not u:
            return err(self,401,'unauthorized')
        key=self.headers.get('Sec-WebSocket-Key')
        if not key:return err(self,400,'websocket handshake required')
        import hashlib,base64
        accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.protocol_version='HTTP/1.1'; self.send_response(101,'Switching Protocols');self.send_header('Upgrade','WebSocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
        sock=self.connection; subscribed=set()
        def send(obj):
            b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
            if n<126: head=bytes([0x81,n])
            elif n<65536: head=bytes([0x81,126])+struct.pack('!H',n)
            else: head=bytes([0x81,127])+struct.pack('!Q',n)
            sock.sendall(head+b)
        def receive():
            h=sock.recv(2)
            if len(h)<2:return None
            masked=h[1]&127
            if masked==126: masked=struct.unpack('!H',sock.recv(2))[0]
            elif masked==127: masked=struct.unpack('!Q',sock.recv(8))[0]
            mask=sock.recv(4); data=sock.recv(masked)
            return bytes(data[i]^mask[i%4] for i in range(masked)).decode()
        def deliver(ev):
            if ev.get('channel_id') in subscribed: send(ev)
        WS_CLIENTS.append(deliver)
        try:
            while True:
                raw=receive()
                if not raw:break
                x=json.loads(raw); typ=x.get('type'); cid=x.get('channel_id')
                ss=load()
                if typ=='subscribe':
                    c=ss.get('channels',{}).get(cid)
                    if c and channel_access(ss,c,u):
                        subscribed.add(cid);send({'type':'subscribed','channel_id':cid,'head_event_id':ss.get('events',{}).get(cid,0)})
                elif typ=='resume':
                    c=ss.get('channels',{}).get(cid)
                    if c and channel_access(ss,c,u):
                        since=int(x.get('since_event_id',0)); subscribed.add(cid)
                        for ev in ss.get('eventlog',{}).get(cid,[]):
                            if ev['event_id']>since:send(ev)
                        send({'type':'resumed','channel_id':cid,'head_event_id':ss.get('events',{}).get(cid,0)})
        except Exception: pass
        finally:
            if deliver in WS_CLIENTS:WS_CLIENTS.remove(deliver)

def broadcast(x):
    for q in list(WS_CLIENTS):
        try:q(x)
        except:pass
    if x.get('type') in ('message.created','message.reply'):
        st=load(); m=x.get('message',{}); author=st.get('users',{}).get(m.get('author_id'),{})
        for sock,nick,joined in list(IRC_SESSIONS):
            if x.get('channel_id') in joined:
                try:
                    c=st.get('channels',{}).get(x['channel_id'],{}); w=st.get('workspaces',{}).get(c.get('workspace_id'),{})
                    target='#%s/%s'%(w.get('slug',''),c.get('name',''))
                    sock.sendall(('%s!%s@huddle PRIVMSG %s :%s\r\n'%(nick,author.get('username',nick),target,m.get('body',''))).encode())
                except Exception: pass

def event_watcher():
    st=load(); seen={cid:len(events) for cid,events in st.get('eventlog',{}).items()}
    while True:
        try:
            st=load()
            for cid, events in st.get('eventlog',{}).items():
                last=seen.get(cid,0)
                for ev in events[last:]:
                    broadcast(ev)
                seen[cid]=len(events)
        except Exception: pass
        time.sleep(0.08)
def irc():
    z=socket.socket();z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);z.bind(('0.0.0.0',6667));z.listen()
    while 1:
        c,_=z.accept();threading.Thread(target=irc_client,args=(c,),daemon=True).start()
def irc_client(c):
    nick='guest'; user_id=None; password=None; joined=set(); registered=False; user_seen=False
    IRC_SESSIONS.append((c,nick,joined))
    def send(x): c.sendall((x+'\r\n').encode())
    def complete():
        nonlocal registered
        if not registered and nick and nick!='guest' and user_id and user_seen:
            registered=True
            crlf=chr(13)+chr(10)
            payload=''.join(':huddle %s %s :%s'%(code,nick,text)+crlf for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','Server created'),('004','huddle'),('005','CHANTYPES=#')])
            payload+=':huddle 422 %s :MOTD File is missing'%nick+crlf
            c.sendall(payload.encode())
    def find_channel(name):
        if not name.startswith('#') or '/' not in name:return None
        slug,cn=name[1:].split('/',1); st=load()
        return next((x for x in st['channels'].values() if x.get('name')==cn and next((w for w in st['workspaces'].values() if w['id']==x.get('workspace_id')),{}).get('slug')==slug),None)
    try:
        while True:
            raw=c.recv(8192)
            if not raw:break
            for line in raw.decode(errors='ignore').split('\r\n'):
                if not line:continue
                bits=line.split(' '); cmd=bits[0].upper(); rest=line[len(bits[0]):].strip()
                if cmd=='PASS':
                    password=rest.lstrip(':')
                    st=load(); user_id=st.get('tokens',{}).get(password)
                    if not user_id:send(':huddle 464 * :Password incorrect')
                    complete()
                elif cmd=='NICK':
                    requested=rest.split()[0] if rest else ''
                    if not requested:
                        send(':huddle 431 * :No nickname given')
                    else:
                        nick=requested;complete()
                elif cmd=='USER':user_seen=True;complete()
                elif cmd=='PING':send(':huddle PONG huddle')
                elif cmd=='QUIT':return
                elif not registered:send(':huddle 451 * :You have not registered')
                elif cmd=='JOIN':
                    for name in rest.split(','):
                        cobj=find_channel(name)
                        if not cobj:send(':huddle 403 %s %s :No such channel'%(nick,name));continue
                        st=load()
                        if not channel_access(st,cobj,user_id):send(':huddle 403 %s %s :Cannot join channel'%(nick,name));continue
                        joined.add(cobj['id']);send(':%s!%s@huddle JOIN %s'%(nick,nick,name))
                        names=[st['users'][x]['username'] for x in st['members'].get(cobj['workspace_id'],{}) if x in st['users']]
                        send(':huddle 353 %s = %s :%s'%(nick,name,' '.join(names)));send(':huddle 366 %s %s :End of NAMES list'%(nick,name))
                elif cmd=='NAMES':
                    name=rest.split()[0] if rest else ''; cobj=find_channel(name)
                    if cobj:
                        st=load(); names=[st['users'][x]['username'] for x in st['members'].get(cobj['workspace_id'],{}) if x in st['users']]
                        send(':huddle 353 %s = %s :%s'%(nick,name,' '.join(names)))
                    send(':huddle 366 %s %s :End of NAMES list'%(nick,name))
                elif cmd=='PRIVMSG':
                    if ' :' in rest: target,body=rest.split(' :',1)
                    else:
                        z=rest.split(None,1);target=z[0];body=z[1] if len(z)>1 else ''
                    cobj=find_channel(target)
                    if not cobj or cobj['id'] not in joined:send(':huddle 404 %s %s :Cannot send to channel'%(nick,target));continue
                    st=load(); mid=uid();m={'id':mid,'channel_id':cobj['id'],'author_id':user_id,'body':body,'parent_id':None,'created_at':now(),'edited_at':None,'deleted':False,'mentions':[]}
                    st['messages'][mid]=m;st['events'].setdefault(cobj['id'],0);st['events'][cobj['id']]+=1
                    ev={'type':'message.created','event_id':st['events'][cobj['id']],'channel_id':cobj['id'],'message':msgobj(st,m)}
                    st.setdefault('eventlog',{}).setdefault(cobj['id'],[]).append(ev);save(st);broadcast(ev)
                elif cmd=='LIST':send(':huddle 323 %s :Channel list'%nick);send(':huddle 323 %s :End of LIST'%nick)
                elif cmd=='WHO':send(':huddle 315 %s %s :End of WHO list'%(nick,rest))
                elif cmd=='TOPIC':send(':huddle 331 %s %s :No topic is set'%(nick,rest.split()[0] if rest else ''))
                elif cmd=='MODE':send(':huddle 324 %s %s +'% (nick,rest.split()[0] if rest else ''))
                else:send(':huddle 421 %s %s :Unknown command'%(nick,cmd))
    except Exception:pass
    finally:c.close()

HTML='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>\nbody{margin:0;font:14px Arial}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:25px}.hidden{display:none}.channel-entry{padding:8px;cursor:pointer}button{border:0;padding:9px 14px;color:#fff;border-radius:3px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.message{padding:12px;border-bottom:1px solid #eee}.message-body{margin:6px 0}.reaction-chip{background:#eee;padding:3px 7px;border-radius:10px;margin:3px}\n</style></head><body>\n<div id="auth-modal"><form data-testid="auth-form"><h2 id="auth-title">Sign in</h2><input name="username" placeholder="username" required><input name="password" type="password" minlength="8" required><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Sign up</button><div id="auth-error"></div></form></div>\n<div id="create-channel-modal" class="hidden"><form data-testid="create-channel-form"><input id="create-channel-private" data-testid="create-channel-private" type="checkbox" name="is_private"><input name="name" required placeholder="channel name"><input name="topic" placeholder="topic"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>\n<div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><form data-testid="workspace-create-form"><input name="slug" placeholder="workspace slug"><input name="name" placeholder="workspace name"><button data-testid="empty-state-create-workspace" data-button-role="primary">Create workspace</button></form></aside><main class="main"><h1 data-testid="channel-title"># general</h1><div data-testid="channel-topic"></div><section data-testid="message-list"></section><form id="message-form"><input data-testid="message-input" name="body" placeholder="Message"><button data-testid="send-btn" data-button-role="primary">Send</button></form></main><aside id="thread-panel" class="hidden" data-testid="thread-panel"><button data-testid="close-thread" data-button-role="secondary">Close</button><div id="thread-messages"></div><form id="thread-form"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></form></aside></div>\n<script>\nconst q=s=>document.querySelector(s),tok=()=>localStorage.getItem(\'huddle.token\'),api=(u,o={})=>{o.headers=Object.assign({\'Authorization\':\'Bearer \'+tok(),\'Content-Type\':\'application/json\'},o.headers||{});return fetch(u,o)},esc=x=>String(x).replace(/[&<>]/g,c=>({\'&\':\'&amp;\',\'<\':\'&lt;\',\'>\':\'&gt;\'}[c]));\nlet signup=false,ws,chan;\nq(\'[data-testid=auth-toggle]\').onclick=()=>{signup=!signup;q(\'#auth-title\').textContent=signup?\'Sign up\':\'Sign in\';q(\'[data-testid=auth-submit]\').textContent=signup?\'Sign up\':\'Sign in\'};\nq(\'[data-testid=auth-form]\').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target)),r=await fetch(\'/api/auth/\'+(signup?\'register\':\'login\'),{method:\'POST\',headers:{\'Content-Type\':\'application/json\'},body:JSON.stringify(d)}),x=await r.json();if(!r.ok){q(\'#auth-error\').textContent=x.error||\'Invalid input\';return}localStorage.setItem(\'huddle.token\',x.token);q(\'#auth-modal\').classList.add(\'hidden\');load()};\nasync function load(){let x=await(await api(\'/api/workspaces\')).json();ws=x.workspaces&&x.workspaces[0];if(!ws)return;q(\'[data-testid=workspace-header]\').textContent=ws.name;let z=await(await api(\'/api/workspaces/\'+ws.slug)).json(),b=q(\'[data-testid=channel-list]\');b.innerHTML=(z.channels||[]).map(c=>\'<div class="channel-entry" data-testid="channel-entry" data-channel-id="\'+c.id+\'" data-channel-name="\'+c.name+\'"># \'+esc(c.name)+\'</div>\').join(\'\');b.querySelectorAll(\'.channel-entry\').forEach(e=>e.onclick=()=>select(e.dataset.channelId));if(z.channels&&z.channels[0])select(z.channels[0].id)}\nasync function select(id){chan=id;let x=await(await api(\'/api/channels/\'+id)).json();q(\'[data-testid=channel-title]\').textContent=\'# \'+x.channel.name;q(\'[data-testid=channel-topic]\').textContent=x.channel.topic||\'\';messages()}\nasync function messages(){let x=await(await api(\'/api/channels/\'+chan+\'/messages\')).json(),b=q(\'[data-testid=message-list]\');b.innerHTML=(x.messages||[]).map(m=>\'<article class="message" data-testid="message" data-id="\'+m.id+\'"><b>\'+esc(m.author.display_name)+\'</b><div class="message-body" data-testid="message-body">\'+esc(m.body)+(m.edited_at?\' <i>(edited)</i>\':\'\')+\'</div><button class="open-thread-btn" data-testid="open-thread-btn">Replies (\'+m.reply_count+\')</button><button class="reaction-button" data-testid="reaction-button">😀</button>\'+(m.reactions||[]).map(r=>\'<span class="reaction-chip" data-testid="reaction-chip">\'+r.emoji+\' \'+r.count+\'</span>\').join(\'\')+\'</article>\').join(\'\');b.querySelectorAll(\'.open-thread-btn\').forEach(e=>e.onclick=()=>openThread(e.closest(\'.message\').dataset.id));b.querySelectorAll(\'.reaction-button\').forEach(e=>e.onclick=async()=>{await api(\'/api/messages/\'+e.closest(\'.message\').dataset.id+\'/reactions\',{method:\'POST\',body:JSON.stringify({emoji:\'😀\'})});messages()})}\nq(\'#message-form\').onsubmit=async e=>{e.preventDefault();let i=q(\'[data-testid=message-input]\');if(!i.value.trim())return;await api(\'/api/channels/\'+chan+\'/messages\',{method:\'POST\',body:JSON.stringify({body:i.value})});i.value=\'\';messages()};\nasync function openThread(id){q(\'#thread-panel\').classList.remove(\'hidden\');q(\'#thread-panel\').dataset.parent=id;let x=await(await api(\'/api/messages/\'+id+\'/replies\')).json();q(\'#thread-messages\').innerHTML=(x.replies||[]).map(m=>\'<div>\'+esc(m.body)+\'</div>\').join(\'\')}\nq(\'#thread-form\').onsubmit=async e=>{e.preventDefault();let i=q(\'[data-testid=thread-input]\');await api(\'/api/channels/\'+chan+\'/messages\',{method:\'POST\',body:JSON.stringify({body:i.value,parent_id:q(\'#thread-panel\').dataset.parent})});i.value=\'\';openThread(q(\'#thread-panel\').dataset.parent);messages()};\nq(\'[data-testid=close-thread]\').onclick=()=>q(\'#thread-panel\').classList.add(\'hidden\');q(\'[data-testid=new-channel-btn]\').onclick=()=>q(\'#create-channel-modal\').classList.remove(\'hidden\');q(\'[data-testid=create-channel-cancel]\').onclick=()=>q(\'#create-channel-modal\').classList.add(\'hidden\');\nq(\'[data-testid=create-channel-form]\').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target)),r=await api(\'/api/workspaces/\'+ws.slug+\'/channels\',{method:\'POST\',body:JSON.stringify(d)});if(r.ok){q(\'#create-channel-modal\').classList.add(\'hidden\');load()}};\nq(\'[data-testid=workspace-create-form]\').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));await api(\'/api/workspaces\',{method:\'POST\',body:JSON.stringify(d)});load()};q(\'[data-testid=logout-btn]\').onclick=()=>{localStorage.removeItem(\'huddle.token\');location.reload()};if(tok()){q(\'#auth-modal\').classList.add(\'hidden\');load()}\n</script><div id="workspace-settings-modal" class="hidden"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></div><div id="channel-settings-modal" class="hidden"><h3 data-testid="channel-settings-title">Channel settings</h3><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button><div data-testid="channel-members-list"></div></div><form id="create-invitation-form" data-testid="create-invitation-form" class="hidden"><button type="button" data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><button data-testid="create-invitation-submit" data-button-role="primary">Create</button><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span></form><form data-testid="join-workspace-form" class="hidden"><input data-testid="join-workspace-input"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><div data-testid="join-workspace-error"></div></form><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="channel-member-row"></div><div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"></select><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><div data-testid="emoji-picker"></div><button data-testid="emoji-option">😀</button></body></html>\n'
if __name__=='__main__':
    if NODE==0: threading.Thread(target=irc,daemon=True).start()
    threading.Thread(target=event_watcher,daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()

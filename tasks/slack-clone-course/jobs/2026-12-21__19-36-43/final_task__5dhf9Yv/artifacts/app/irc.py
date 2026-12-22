import asyncio, os, re, sqlite3, json, core
DB='/app/data/huddle.db'
OPEN=set()
SENDING={}
EVENT_WAKE=asyncio.Event()
KNOWN={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
NICK_RE=re.compile(r'^[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}$')
def conn():
    d=sqlite3.connect(DB); d.row_factory=sqlite3.Row; return d
def line(c,text):
    c.w.write((text+'\r\n').encode())
async def flush(c): await c.w.drain()
def target(c): return c.nick or '*'
def numeric(c,code,rest):
    line(c,':huddle %s %s %s'%(code,target(c),rest))
def parse(raw):
    x=raw.decode(errors='replace').rstrip('\r\n')
    if not x: return None,[]
    if x.startswith(':'):
        x=x.split(' ',1)[1] if ' ' in x else ''
    if not x: return None,[]
    p=x.split(' ',1); cmd=p[0].upper(); tail=p[1] if len(p)>1 else ''
    args=[]; 
    while tail:
        if tail.startswith(':'): args.append(tail[1:]); break
        if ' ' in tail:
            a,tail=tail.split(' ',1)
            if a: args.append(a)
            tail=tail.lstrip()
        else:
            args.append(tail); break
    return cmd,args

def irc_post(channel_id,user_id,text):
    c=core.get_channel(channel_id)
    if c['is_archived'] or not core.can_access(user_id,channel_id): return None
    with core.tx():
        cur=core.db.execute('insert into messages(channel_id,author_id,body,parent_id,event_id,created_at,edited_at,deleted) values(?,?,?,?,?,?,?,0)',(channel_id,user_id,text,None,0,core.now(),None))
        mid=cur.lastrowid
        for x in core.resolve_mentions(text,user_id,c['workspace_id'],channel_id):
            core.db.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,x))
        m=core.db.execute('select * from messages where id=?',(mid,)).fetchone()
        eid,frame=core.emit(channel_id,'message.created',{'message':core.message_obj(m)})
        core.db.execute('update messages set event_id=? where id=?',(eid,mid))
    return mid

async def deliver(row):
    try: frame=json.loads(row['payload'])
    except Exception: return
    if frame.get('type')!='message.created': return
    m=frame.get('message',{}); mid=m.get('id'); sender,prefix=SENDING.pop(mid,(None,None))
    if not prefix:
        u=core.user_by_id(m.get('author_id')); prefix=(u['username']+'!'+u['username']+'@huddle') if u else 'huddle!huddle@huddle'
    c=core.get_channel(row['channel_id']); w=core.db.execute('select slug from workspaces where id=?',(c['workspace_id'],)).fetchone()
    name='#%s/%s'%(w['slug'],c['name'])
    for x in list(OPEN):
        if x is sender or row['channel_id'] not in x.joined: continue
        for ln in str(m.get('body','')).split('\n'):
            ln=ln.replace('\r','')
            if ln: line(x,':%s PRIVMSG %s :%s'%(prefix,name,ln))
        try: await x.w.drain()
        except Exception: pass

async def tail_loop():
    pos=core.db.execute('select coalesce(max(seq),0) from events').fetchone()[0]
    while True:
        try:
            await asyncio.wait_for(EVENT_WAKE.wait(),timeout=.1)
        except asyncio.TimeoutError: pass
        EVENT_WAKE.clear()
        rows=core.db.execute('select seq,channel_id,payload from events where seq>? order by seq',(pos,)).fetchall()
        for row in rows:
            pos=row['seq']; await deliver(row)
class Client:
    def __init__(self,r,w):
        self.r=r; self.w=w; self.user=None; self.nick=None; self.uname=None
        self.registered=False; self.joined={}
    async def send_names(self,name):
        names=[]
        for x in list(OPEN):
            if name in x.joined.values() and x.nick: names.append(x.nick)
        numeric(self,'353','= %s :%s'%(name,' '.join(names)))
        numeric(self,'366','%s :End of /NAMES list'%name)
    async def register(self):
        if self.registered or not self.user or not self.nick or not self.uname: return
        self.registered=True
        line(self,':huddle 001 %s :Welcome to the Huddle IRC gateway %s!%s@huddle'%(self.nick,self.nick,self.uname))
        line(self,':huddle 002 %s :Your host is huddle'%self.nick)
        line(self,':huddle 003 %s :This server was created today'%self.nick)
        line(self,':huddle 004 %s huddle huddle-1.0 o nt'%self.nick)
        line(self,':huddle 005 %s CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'%self.nick)
        line(self,':huddle 422 %s :MOTD File is missing'%self.nick)
        await flush(self)
    def channel(self,name):
        if not name.startswith('#') or name.count('/')!=1: return None
        slug,ch=name[1:].split('/',1)
        d=conn(); r=d.execute('select c.*,w.join_mode,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and c.is_dm=0',(slug,ch)).fetchone(); d.close()
        return r
    async def join(self,name):
        c=self.channel(name)
        if not c:
            numeric(self,'403','%s :No such channel'%name); return
        d=conn(); m=d.execute('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],self.user['id'])).fetchone()
        if not m:
            role=d.execute('select role from members where workspace_id=? and user_id=?',(c['workspace_id'],self.user['id'])).fetchone()
            if c['is_archived'] or c['is_private'] or (not role and c['join_mode']!='open') or (role and role['role']=='guest') or (role and role['role'] not in ('owner','admin','member')) or c['join_mode']=='invite_only':
                d.close(); numeric(self,'403','%s :No such channel'%name); return
            with core.tx():
                if not role:
                    core.db.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(c['workspace_id'],self.user['id'],'member',core.now()))
                core.db.execute('insert or ignore into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(c['id'],self.user['id'],core.now()))
                u=core.user_obj(core.user_by_id(self.user['id']))
                core.emit(c['id'],'member.joined',{'user_id':self.user['id'],'user':u})
        d.close(); self.joined[c['id']]=name
        line(self,':%s!%s@huddle JOIN %s'%(self.nick,self.uname,name))
        await self.send_names(name); await flush(self)
    async def dispatch(self,cmd,a):
        if cmd not in KNOWN: numeric(self,'421','%s :Unknown command'%cmd); return
        if cmd=='QUIT': raise EOFError()
        if cmd=='PASS':
            if self.registered: numeric(self,'462',':You may not reregister'); return
            if not a: numeric(self,'461','PASS :Not enough parameters'); return
            d=conn(); self.user=d.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(a[0],)).fetchone(); d.close()
            if not self.user: numeric(self,'464','%s :Password incorrect'%target(self))
            await self.register(); return
        if cmd=='NICK':
            if self.registered:
                if not a: numeric(self,'431',':No nickname given'); return
                if not NICK_RE.fullmatch(a[0]): numeric(self,'432','%s :Erroneous nickname'%a[0]); return
                if any(x is not self and x.nick and x.nick.lower()==a[0].lower() for x in OPEN):
                    numeric(self,'433','%s :Nickname is already in use'%a[0]); return
                old=self.nick; self.nick=a[0]; line(self,':%s!%s@huddle NICK :%s'%(old,self.uname,self.nick)); await flush(self); return
            if not a: numeric(self,'431',':No nickname given'); return
            n=a[0]
            if not NICK_RE.fullmatch(n): numeric(self,'432','%s :Erroneous nickname'%n); return
            if any(x is not self and x.nick and x.nick.lower()==n.lower() for x in OPEN): numeric(self,'433','%s :Nickname is already in use'%n); return
            self.nick=n
            if self.user is None and self.uname: numeric(self,'464','%s :Password incorrect'%self.nick)
            await self.register(); return
        if cmd=='USER':
            if self.registered: numeric(self,'462',':You may not reregister'); return
            if not a: numeric(self,'461','USER :Not enough parameters'); return
            self.uname=a[0]
            if self.user is None and self.nick: numeric(self,'464','%s :Password incorrect'%self.nick)
            await self.register(); return
        if cmd=='PING':
            if a: line(self,':huddle PONG huddle :%s'%a[0]); await flush(self)
            return
        if cmd=='PONG': return
        if not self.registered:
            if cmd in {'JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}: numeric(self,'451',':You have not registered')
            return
        if cmd=='PRIVMSG':
            if len(a)<2: numeric(self,'461','PRIVMSG :Not enough parameters'); return
            name,text=a[0],a[1]
            if not text.strip(): numeric(self,'412',':No text to send'); return
            if not name.startswith('#'): numeric(self,'401','%s :No such nick/channel'%name); return
            c=self.channel(name)
            if not c or c['id'] not in self.joined or c['is_archived'] or not core.can_access(self.user['id'],c['id']):
                numeric(self,'404','%s :Cannot send to channel'%name); return
            mid=irc_post(c['id'],self.user['id'],text)
            if mid is not None:
                SENDING[mid]=(self,self.nick+'!'+self.uname+'@huddle')
                EVENT_WAKE.set()
            return
        if cmd=='JOIN':
            if not a: numeric(self,'461','JOIN :Not enough parameters'); return
            for n in a[0].split(','): await self.join(n)
        elif cmd=='NAMES':
            if not a: numeric(self,'366','* :End of /NAMES list')
            elif a[0] in self.joined.values(): await self.send_names(a[0])
            else: numeric(self,'366','%s :End of /NAMES list'%a[0])
        elif cmd=='WHO':
            numeric(self,'315','%s :End of /WHO list'%(a[0] if a else '*'))
        elif cmd=='LIST':
            line(self,':huddle 321 %s Channel :Users Name'%self.nick)
            d=conn()
            for r in d.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id join channel_members cm on cm.channel_id=c.id where cm.user_id=? and c.is_dm=0 order by c.id',(self.user['id'],)):
                n='#%s/%s'%(r['slug'],r['name']); count=d.execute('select count(*) from channel_members where channel_id=?',(r['id'],)).fetchone()[0]; line(self,':huddle 322 %s %s %s :%s'%(self.nick,n,count,r['topic']))
            d.close(); numeric(self,'323',':End of /LIST')
        elif cmd in ('TOPIC','MODE'):
            if not a: numeric(self,'461','%s :Not enough parameters'%cmd); return
            if cmd=='MODE' and not a[0].startswith('#'): numeric(self,'221','+i'); return
            n=a[0]
            c=self.channel(n)
            if not c or c['id'] not in self.joined: numeric(self,'403','%s :No such channel'%n)
            elif cmd=='TOPIC':
                if c['topic']: numeric(self,'332','%s :%s'%(n,c['topic']))
                else: numeric(self,'331','%s :No topic is set'%n)
            else: numeric(self,'324','%s +nt'%n)
        await flush(self)
async def handle(r,w):
    c=Client(r,w); OPEN.add(c)
    try:
        while True:
            raw=await r.readline()
            if not raw: break
            parsed=parse(raw)
            if parsed[0]: await c.dispatch(*parsed)
    except (EOFError,ConnectionError): pass
    finally:
        OPEN.discard(c); w.close()
async def main():
    asyncio.create_task(tail_loop())
    s=await asyncio.start_server(handle,'0.0.0.0',6667,reuse_address=True)
    async with s: await s.serve_forever()
asyncio.run(main())

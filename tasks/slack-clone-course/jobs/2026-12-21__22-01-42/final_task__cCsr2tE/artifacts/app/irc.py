import asyncio,os,re,json
from core import db,tx,now,role_of,is_ch_member,get_channel,user_by_id,user_obj,emit,head,can_access,message_obj,resolve_mentions
CLIENTS=[]
IRC_WAKE=asyncio.Event()
ORIGINS={}
def parse_line(line):
    line=line.rstrip('\r\n')
    if not line:return None,[]
    if line.startswith(':'):
        line=line.split(' ',1)[1] if ' ' in line else ''
    if not line:return None,[]
    a=line.split(' ',1); cmd=a[0].upper(); rest=a[1] if len(a)>1 else ''
    out=[]
    while rest:
        if rest.startswith(':'):out.append(rest[1:]);break
        if ' ' in rest:
            x,rest=rest.split(' ',1);rest=rest.lstrip()
        else:x,rest=rest,''
        if x:out.append(x)
    return cmd,out
def target(s):return s['nick'] or '*'
async def send(s,text):s['w'].write((text+'\r\n').encode());await s['w'].drain()
async def num(s,code,rest):await send(s,':huddle %s %s %s'%(code,target(s),rest))
def find_channel(name):
    if not isinstance(name,str) or not name.startswith('#') or '/' not in name[1:]:return None
    slug,cname=name[1:].split('/',1)
    c=db();r=c.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and c.is_dm=0',(slug,cname)).fetchone();c.close();return r
def irc_name(c):
    d=db();r=d.execute('select slug from workspaces where id=?',(c['workspace_id'],)).fetchone();d.close()
    return '#%s/%s'%(r['slug'],c['name']) if r else ''
async def names_reply(s,name,c):
    vals=[]
    if c and c['id'] in s['joined']:
        for x in CLIENTS:
            if c['id'] in x['joined'] and x['nick']:vals.append(x['nick'])
    await num(s,'353','= %s :%s'%(name,' '.join(vals)))
    await num(s,'366','%s :End of /NAMES list'%name)
async def try_register(s):
    if not s['registered'] and s['user'] and s['nick'] and not s['authed']:
        await num(s,'464',':Password incorrect')
        return
    if not s['registered'] and s['user'] and s['nick'] and s['authed']:
        s['registered']=True;n=s['nick'];u=s['user']
        for code,rest in [('001',':Welcome to the Huddle IRC gateway %s!%s@huddle'%(n,u)),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]:await num(s,code,rest)
async def join_one(s,name):
    c=find_channel(name)
    if not c: await num(s,'403','%s :No such channel'%name);return
    d=db();u=s['uid'];w=d.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
    allowed=True
    if c['is_archived'] or c['is_private'] or c['is_dm']:allowed=is_ch_member(d,c,u)
    else:
        role=role_of(d,w['id'],u) if w else None
        if not is_ch_member(d,c,u):
            if role=='guest' or (not role and (not w or w['join_mode']!='open')):allowed=False
            elif not role:
                d.execute('insert into members(workspace_id,user_id,role,joined_at) values(?,?,?,?)',(w['id'],u,'member',now()))
            if allowed and not is_ch_member(d,c,u):
                with tx(d):
                    d.execute('insert into channel_members(channel_id,user_id,joined_at) values(?,?,?)',(c['id'],u,now()))
                    emit(d,c['id'],'member.joined',{'user_id':u,'user':user_obj(user_by_id(d,u))})
        d.commit()
    d.close()
    if not allowed:await num(s,'403','%s :No such channel'%name);return
    s['joined'][c['id']]=name;await send(s,':%s!%s@huddle JOIN %s'%(s['nick'],s['user'],name));await names_reply(s,name,c)

def irc_post(chid,uid,body):
    c=db(); ch=c.execute('select * from channels where id=?',(chid,)).fetchone()
    if not ch or ch['is_archived'] or not can_access(c,ch,uid): c.close(); return None
    with tx(c):
        cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(chid,uid,body,None,now()))
        mid=cur.lastrowid
        for x in resolve_mentions(c,body,ch,uid): c.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,x))
        r=c.execute('select * from messages where id=?',(mid,)).fetchone()
        emit(c,chid,'message.created',{'message':message_obj(c,r)})
    c.close(); return mid
async def deliver(row):
    try: frame=json.loads(row['payload'])
    except Exception:return
    if frame.get('type')!='message.created':return
    m=frame.get('message',{}); mid=m.get('id'); origin=ORIGINS.pop(mid,None)
    prefix=origin[1] if origin else '%s!%s@huddle'%(m.get('author',{}).get('username','user'),m.get('author',{}).get('username','user'))
    c=db(); ch=c.execute('select * from channels where id=?',(row['channel_id'],)).fetchone()
    if not ch:c.close();return
    name=irc_name(ch);c.close()
    for x in list(CLIENTS):
        if x is not (origin[0] if origin else None) and row['channel_id'] in x['joined']:
            for line in str(m.get('body','')).split('\n'):
                line=line.replace('\r','')
                if line: await send(x,':%s PRIVMSG %s :%s'%(prefix,name,line))
async def irc_tail():
    c=db(); pos=c.execute('select coalesce(max(seq),0) n from events').fetchone()['n'];c.close()
    while True:
        try:
            await asyncio.wait_for(IRC_WAKE.wait(),.1)
        except asyncio.TimeoutError: pass
        IRC_WAKE.clear()
        c=db(); rows=c.execute('select seq,channel_id,payload from events where seq>? order by seq',(pos,)).fetchall();c.close()
        for r in rows:
            pos=r['seq']; await deliver(r)
async def handle_privmsg(s,a):
    if len(a)<2: await num(s,'461','PRIVMSG :Not enough parameters'); return
    name,text=a[0],a[1]
    if not name.startswith('#'): await num(s,'401','%s :No such nick/channel'%name); return
    c=find_channel(name)
    if not c or c['id'] not in s['joined']: await num(s,'404','%s :Cannot send to channel'%name); return
    if not isinstance(text,str) or not text.strip(): await num(s,'412',':No text to send'); return
    mid=irc_post(c['id'],s['uid'],text)
    if mid is None: await num(s,'404','%s :Cannot send to channel'%name); return
    ORIGINS[mid]=(s,'%s!%s@huddle'%(s['nick'],s['user'])); IRC_WAKE.set()

async def dispatch(s,cmd,a):
    if cmd=='PASS':
        if s['registered']:await num(s,'462',':You may not reregister');return
        if not a:await num(s,'461','* PASS :Not enough parameters');return
        c=db();r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(a[0],)).fetchone();c.close()
        if not r:await num(s,'464','* :Password incorrect')
        else:s['uid']=r['id'];s['authed']=True;await try_register(s)
    elif cmd=='NICK':
        if s['registered'] and not a:await num(s,'431',':No nickname given');return
        if not a:await num(s,'431',':No nickname given');return
        n=a[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}',n):await num(s,'432','%s :Erroneous nickname'%n);return
        if any(x is not s and x['nick'] and x['nick'].lower()==n.lower() for x in CLIENTS):await num(s,'433','%s :Nickname is already in use'%n);return
        old=s['nick'];s['nick']=n
        if s['registered']:await send(s,':%s!%s@huddle NICK :%s'%(old,s['user'],n))
        else:await try_register(s)
    elif cmd=='USER':
        if s['registered']:await num(s,'462',':You may not reregister');return
        if not a:await num(s,'461','* USER :Not enough parameters');return
        s['user']=a[0];await try_register(s)
    elif cmd=='PING':
        await send(s,':huddle PONG huddle :%s'%(a[0] if a else ''))
    elif cmd=='PONG':pass
    elif cmd=='QUIT':raise EOFError()
    elif cmd not in ('JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):await num(s,'421','%s :Unknown command'%cmd)
    elif not s['registered']:await num(s,'451',':You have not registered')
    elif cmd=='PRIVMSG':
        await handle_privmsg(s,a)
    elif cmd=='JOIN':
        if not a:await num(s,'461','JOIN :Not enough parameters');return
        for n in a[0].split(','):await join_one(s,n)
    elif cmd=='NAMES':
        if not a:await num(s,'366','* :End of /NAMES list');return
        c=find_channel(a[0]);await names_reply(s,a[0],c) if c and c['id'] in s['joined'] else await num(s,'366','%s :End of /NAMES list'%a[0])
    elif cmd=='WHO':await num(s,'315','%s :End of /WHO list'%(a[0] if a else '*'))
    elif cmd=='LIST':
        await num(s,'321','Channel :Users Name');d=db()
        for c in d.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id order by c.id'):
            if c['id'] in s['joined']:
                n=d.execute('select count(*) n from channel_members where channel_id=?',(c['id'],)).fetchone()['n'];await num(s,'322','#%s/%s %s :%s'%(c['slug'],c['name'],n,c['topic'] or ''))
        d.close();await num(s,'323',':End of /LIST')
    elif cmd in ('TOPIC','MODE'):
        if not a:await num(s,'461','%s :Not enough parameters'%cmd);return
        c=find_channel(a[0])
        if cmd=='MODE' and c is None and a[0].lower()==(s['nick'] or '').lower():await num(s,'221','+i');return
        if not c or c['id'] not in s['joined']:await num(s,'403','%s :No such channel'%a[0]);return
        if cmd=='MODE':await num(s,'324','%s +nt'%a[0])
        else:
            if c['topic']:await num(s,'332','%s :%s'%(a[0],c['topic']))
            else:await num(s,'331','%s :No topic is set'%a[0])
async def handle_client(r,w):
    s={'r':r,'w':w,'uid':None,'nick':None,'user':None,'authed':False,'registered':False,'joined':{}}
    CLIENTS.append(s)
    try:
        while True:
            line=await r.readline()
            if not line:break
            x=parse_line(line.decode(errors='replace'))
            if x[0]:await dispatch(s,x[0],x[1])
    except (EOFError,ConnectionError):pass
    finally:
        if s in CLIENTS:
            CLIENTS.remove(s)
        w.close()
        await w.wait_closed()
async def main():
    parent=os.getppid()
    async def guard():
        while True:
            await asyncio.sleep(.1)
            if os.getppid()!=parent:os._exit(0)
    asyncio.create_task(guard())
    srv=await asyncio.start_server(handle_client,'0.0.0.0',6667,reuse_address=True)
    asyncio.create_task(irc_tail())
    async with srv:await srv.serve_forever()
if __name__=='__main__':asyncio.run(main())

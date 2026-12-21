import asyncio,os,re,sys,json
from core import CONN,tx,now,role_of,is_ch_member,get_channel,channel_obj,message_obj,emit,resolve_mentions
CLIENTS=[]
IRC_SENT={}
TAIL_POS=0
def line(code,target,rest): return f':huddle {code} {target} {rest}\r\n'
def parse_line(raw):
    s=raw.decode(errors='replace').strip('\r\n')
    if not s:return None,[]
    if s.startswith(':') and ' ' in s:s=s.split(' ',1)[1]
    if ' :' in s:
        a,b=s.split(' :',1);return (a.split()[0].upper(),a.split()[1:]+[':'+b])
    p=s.split();return (p[0].upper(),p[1:])
def valid_nick(n): return bool(re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}',n or ''))
def find_channel(name):
    if not name.startswith('#') or '/' not in name[1:]:return None
    slug,cn=name[1:].split('/',1)
    return CONN.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and c.is_dm=0',(slug,cn)).fetchone()
async def send(w,s): w.write(s.encode());await w.drain()
async def registration(st,w):
    if st['nick'] and st['username'] and not st['user'] and not st['registered']:
        await send(w,line('464',st['nick'],':Password incorrect'))
    if st['user'] and st['nick'] and st['username'] and not st['registered']:
        st['registered']=True;n=st['nick'];u=st['username']
        for code,rest in [('001',f':Welcome to the Huddle IRC gateway {n}!{u}@huddle'),('002',':Your host is huddle'),('003',':This server was created today'),('004','huddle huddle-1.0 o nt'),('005','CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',':MOTD File is missing')]:
            await send(w,line(code,n,rest))
async def names(st,w,name):
    c=find_channel(name)
    if not c or c['id'] not in st['joined']:
        await send(w,line('366',st['nick'],f'{name} :End of /NAMES list'));return
    ns=[]
    for x in CLIENTS:
        if x.get('registered') and c['id'] in x.get('joined',{}):ns.append(x['nick'])
    await send(w,line('353',st['nick'],f'= {name} :{" ".join(ns)}'))
    await send(w,line('366',st['nick'],f'{name} :End of /NAMES list'))

def irc_post(cid,uid,body):
    c=get_channel(cid)
    if c['is_archived'] or not is_ch_member(uid,cid): return None
    t=now()
    with tx() as x:
        mid=x.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(cid,uid,body,None,t)).lastrowid
        for mentioned in resolve_mentions(x,body,uid,cid,c['workspace_id']):
            x.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,mentioned))
        m=x.execute('select * from messages where id=?',(mid,)).fetchone()
        fr=emit(x,cid,'message.created',{'message':message_obj(m)})
        x.execute('update messages set event_id=? where id=?',(fr['event_id'],mid))
    return mid
async def deliver(row):
    try: frame=json.loads(row['payload'])
    except Exception:return
    if row['kind']!='message.created':return
    m=frame.get('message',{});mid=m.get('id');src=IRC_SENT.pop(mid,None)
    if src: sender,prefix=src
    else:
        u=m.get('author',{});sender=None;prefix=f"{u.get('username','user')}!{u.get('username','user')}@huddle"
    c=CONN.execute('select c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(row['channel_id'],)).fetchone()
    if not c:return
    name=f'#{c["slug"]}/{c["name"]}'
    for st in list(CLIENTS):
        if st is sender or row['channel_id'] not in st.get('joined',{}):continue
        for text in str(m.get('body','')).split('\n'):
            text=text.replace('\r','')
            if text:
                try: await send(st['_writer'],f':{prefix} PRIVMSG {name} :{text}\r\n')
                except Exception:pass
async def tail_loop():
    global TAIL_POS
    TAIL_POS=CONN.execute('select coalesce(max(seq),0) from events').fetchone()[0]
    while True:
        for r in CONN.execute('select seq,channel_id,event_id,kind,payload from events where seq>? order by seq',(TAIL_POS,)).fetchall():
            TAIL_POS=r['seq'];await deliver(r)
        await asyncio.sleep(.1)
async def handle(r,w):
    st={'user':None,'nick':None,'username':None,'registered':False,'joined':{},'_writer':w}
    CLIENTS.append(st)
    try:
        while True:
            raw=await r.readline()
            if not raw:break
            parsed=parse_line(raw)
            if not parsed:continue
            cmd,args=parsed;target=st['nick'] or '*'
            if cmd not in {'PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}:
                await send(w,line('421',target,f'{cmd} :Unknown command'));continue
            if cmd=='QUIT':
                w.close(); break
            if cmd=='PASS':
                if st['registered']: await send(w,line('462',target,':You may not reregister'));continue
                if not args: await send(w,line('461','*','PASS :Not enough parameters'));continue
                t=args[0].lstrip(':');u=CONN.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
                if not u: await send(w,line('464',target,':Password incorrect'))
                else:st['user']=u
                await registration(st,w);continue
            if cmd=='NICK':
                if not args:await send(w,line('431',target,':No nickname given'));continue
                n=args[0].lstrip(':')
                if not valid_nick(n):await send(w,line('432',target,f'{n} :Erroneous nickname'));continue
                if any(x is not st and x.get('nick','').lower()==n.lower() for x in CLIENTS):await send(w,line('433',target,f'{n} :Nickname is already in use'));continue
                old=st['nick'];st['nick']=n
                if st['registered'] and old:await send(w,f':{old}!{st["username"]}@huddle NICK :{n}\r\n')
                await registration(st,w);continue
            if cmd=='USER':
                if st['registered']:await send(w,line('462',target,':You may not reregister'));continue
                if not args:await send(w,line('461',target,'USER :Not enough parameters'));continue
                st['username']=args[0];await registration(st,w);continue
            if cmd=='PING':
                await send(w,':huddle PONG huddle :'+(args[0].lstrip(':') if args else '')+'\r\n');continue
            if cmd=='PONG': continue
            if not st['registered']:
                await send(w,line('451',target,':You have not registered'));continue
            if cmd=='JOIN':
                if not args:await send(w,line('461',target,'JOIN :Not enough parameters'));continue
                for name in args[0].split(','):
                    name=name.lstrip(':');c=find_channel(name)
                    wrow=CONN.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone() if c else None
                    rr=role_of(st['user']['id'],c['workspace_id']) if c else None
                    if not c or c['is_archived'] or (c['is_private'] and not is_ch_member(st['user']['id'],c['id'])) or (not is_ch_member(st['user']['id'],c['id']) and rr=='guest') or (not is_ch_member(st['user']['id'],c['id']) and rr is None and (not wrow or wrow['join_mode']!='open')):
                        await send(w,line('403',st['nick'],f'{name} :No such channel'));continue
                    if not is_ch_member(st['user']['id'],c['id']):
                        with tx() as x:
                            wrow=x.execute('select * from workspaces where id=?',(c['workspace_id'],)).fetchone()
                            if not role_of(st['user']['id'],c['workspace_id']) and wrow['join_mode']=='open':
                                x.execute('insert or ignore into members values(?,?,?,?)',(c['workspace_id'],st['user']['id'],'member',now()))
                            x.execute('insert or ignore into channel_members values(?,?,?)',(c['id'],st['user']['id'],now()))
                            u=st['user']; emit(x,c['id'],'member.joined',{'user_id':u['id'],'user':{'id':u['id'],'username':u['username'],'display_name':u['display_name'],'timezone':u['timezone'],'avatar_url':u['avatar_url'],'status_text':u['status_text'],'status_emoji':u['status_emoji']}})
                    st['joined'][c['id']]=name
                    await send(w,f':{st["nick"]}!{st["username"]}@huddle JOIN {name}\r\n');await names(st,w,name)
                continue
            if cmd=='PRIVMSG':
                if len(args)<2:
                    await send(w,line('461',st['nick'],'PRIVMSG :Not enough parameters'));continue
                target=args[0];body=args[1].lstrip(':')
                if not body.strip():
                    await send(w,line('412',st['nick'],':No text to send'));continue
                if not target.startswith('#'):
                    await send(w,line('401',st['nick'],f'{target} :No such nick/channel'));continue
                c=find_channel(target)
                if not c or c['id'] not in st['joined']:
                    await send(w,line('404',st['nick'],f'{target} :Cannot send to channel'));continue
                mid=irc_post(c['id'],st['user']['id'],body)
                if mid is None:
                    await send(w,line('404',st['nick'],f'{target} :Cannot send to channel'));continue
                IRC_SENT[mid]=(st,f"{st['nick']}!{st['username']}@huddle")
                continue
            if cmd=='NAMES':
                await names(st,w,args[0] if args else '*');continue
            if cmd=='WHO':await send(w,line('315',st['nick'],f'{args[0] if args else "*"} :End of /WHO list'));continue
            if cmd=='LIST':
                await send(w,line('321',st['nick'],'Channel :Users Name'))
                for c in CONN.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id order by c.id'):
                    if c['id'] in st['joined']:await send(w,line('322',st['nick'],f'#{c["slug"]}/{c["name"]} 1 :{c["topic"]}'))
                await send(w,line('323',st['nick'],':End of /LIST'));continue
            if cmd in ('TOPIC','MODE'):
                name=args[0] if args else None
                if not name:await send(w,line('461',st['nick'],f'{cmd} :Not enough parameters'));continue
                if cmd=='MODE' and not name.startswith('#'):await send(w,line('221',st['nick'],'+i'));continue
                c=find_channel(name)
                if not c or c['id'] not in st['joined']:await send(w,line('403',st['nick'],f'{name} :No such channel'));continue
                if cmd=='MODE':await send(w,line('324',st['nick'],f'{name} +nt'))
                elif c['topic']:await send(w,line('332',st['nick'],f'{name} :{c["topic"]}'))
                else:await send(w,line('331',st['nick'],f'{name} :No topic is set'))
    finally:
        if st in CLIENTS: CLIENTS.remove(st)
async def main():
    srv=await asyncio.start_server(handle,'0.0.0.0',6667,reuse_address=True)
    asyncio.create_task(tail_loop())
    async with srv:await srv.serve_forever()
if __name__=='__main__':asyncio.run(main())

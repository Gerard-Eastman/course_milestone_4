import asyncio, os, sys, re
from core import db,tx,now,token_user,role_of,is_ch_member,as_id,user_obj,emit,message_obj,message_obj_conn,can_access
HOST='0.0.0.0'; PORT=6667; CLIENTS=[]; PARENT=os.getppid(); WAKE=asyncio.Event(); MESSAGE_SENDERS={}
def resolve_mentions(uid,cid,body):
    import re
    c=db(); ch=c.execute('select workspace_id from channels where id=?',(cid,)).fetchone()
    if not ch: c.close(); return []
    cm=[x['user_id'] for x in c.execute('select user_id from channel_members where channel_id=? order by rowid',(cid,)).fetchall()]
    mem={x['user_id'] for x in c.execute('select user_id from members where workspace_id=?',(ch['workspace_id'],)).fetchall()}
    out=[]
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])',body):
        name=m.group(1).split('-',1)[0]
        ids=cm if name=='channel' else []
        if name not in ('channel','here'):
            marks=','.join('?'*len(mem))
            u=c.execute('select id from users where username=? and id in ('+marks+')',(name,*mem)).fetchone() if mem else None
            ids=[u['id']] if u else []
        for x in ids:
            if x!=uid and x not in out: out.append(x)
    c.close(); return out
def parse_line(line):
    line=line.rstrip('\r\n')
    if not line:return None,[]
    if line.startswith(':'):
        line=line.split(' ',1)[1] if ' ' in line else ''
    if not line:return None,[]
    parts=[]; cur=''
    bits=line.split(' ')
    i=0
    while i<len(bits):
        x=bits[i]
        if x.startswith(':'):
            parts.append(x[1:]+' '+ ' '.join(bits[i+1:]) if i+1<len(bits) else x[1:]); break
        if x!='':parts.append(x)
        i+=1
    return (parts[0].upper(),parts[1:]) if parts else (None,[])
def line(code,target,rest=''):
    return ':huddle %s %s %s\r\n'%(code,target,rest)
def chan(name):
    if not isinstance(name,str) or not name.startswith('#'): return None
    c=db(); r=c.execute("select c.*,w.slug,w.join_mode,w.owner_id from channels c left join workspaces w on w.id=c.workspace_id where w.slug||'/'||c.name=? and c.is_dm=0",(name[1:],)).fetchone(); c.close(); return r
def prefix(st):
    return '%s!%s@huddle'%(st['nick'],st.get('username') or st['nick'])
async def send(st,x):
    st['writer'].write(x.encode()); await st['writer'].drain()
async def registered(st):
    return st.get('userrow') is not None and st.get('nick') and st.get('username')
async def finish_reg(st):
    if st.get('registered') or not await registered(st): return
    st['registered']=True; n=st['nick']; u=st['username']
    for x in [('001',n,':Welcome to the Huddle IRC gateway %s!%s@huddle'%(n,u)),('002',n,':Your host is huddle'),('003',n,':This server was created today'),('004',n,'huddle huddle-1.0 o nt'),('005',n,'CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'),('422',n,':MOTD File is missing')]:
        await send(st,line(*x))
def target(st): return st.get('nick') or '*'
async def names(st,r,name):
    nicks=[]
    for x in list(CLIENTS):
        if r['id'] in x.get('joined',{}) and x.get('registered'): nicks.append(x['nick'])
    await send(st,line('353',st['nick'],'= %s :%s'%(name,' '.join(nicks))))
    await send(st,line('366',st['nick'],'%s :End of /NAMES list'%name))
def irc_post(cid,uid,body):
    mention_ids=resolve_mentions(uid,cid,body)
    with tx() as c:
        ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
        if not ch or ch['is_archived'] or not can_access(uid,ch): return None
        t=now()
        c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,?,?,0)',(cid,uid,body,None,t))
        mid=c.execute('select last_insert_rowid() id').fetchone()['id']
        for x in mention_ids: c.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,x))
        r=c.execute('select * from messages where id=?',(mid,)).fetchone()
        mo=message_obj_conn(c,r)
        eid,frame=emit(c,cid,'message.created',{'message':mo})
        c.execute('update messages set event_id=? where id=?',(eid,mid))
        return mid

async def deliver(row):
    import json
    try: frame=json.loads(row['payload'])
    except Exception: return
    if frame.get('type')!='message.created': return
    m=frame.get('message',{}); mid=m.get('id'); cid=frame.get('channel_id')
    sender=MESSAGE_SENDERS.pop(mid,None)
    if sender:
        source,prefix=sender
    else:
        source=None
        c=db(); u=c.execute('select username from users where id=?',(m.get('author_id'),)).fetchone(); c.close()
        prefix=(u['username'] if u else 'user')+'!'+(u['username'] if u else 'user')+'@huddle'
    c=db(); r=c.execute('select w.slug,c.name from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(cid,)).fetchone(); c.close()
    if not r:return
    name='#%s/%s'%(r['slug'],r['name'])
    for st in list(CLIENTS):
        if st is source or not st.get('registered') or cid not in st.get('joined',{}): continue
        for ln in str(m.get('body','')).split('\n'):
            ln=ln.replace('\r','')
            if ln:
                try: await send(st,':%s PRIVMSG %s :%s\r\n'%(prefix,name,ln))
                except Exception: pass

async def irc_tail():
    c=db(); pos=c.execute('select coalesce(max(seq),0) n from events').fetchone()['n']; c.close()
    while True:
        try:
            try: await asyncio.wait_for(WAKE.wait(),.1)
            except asyncio.TimeoutError: pass
            WAKE.clear()
            c=db(); rows=c.execute('select seq,payload from events where seq>? order by seq limit 1000',(pos,)).fetchall(); c.close()
            for row in rows:
                pos=row['seq']; await deliver(row)
        except Exception:
            await asyncio.sleep(.1)

async def handle(st,cmd,args):
    n=target(st)
    if cmd=='PASS':
        if not args: await send(st,line('461','*','PASS :Not enough parameters')); return
        if st.get('registered'): await send(st,line('462',n,':You may not reregister')); return
        u=token_user(args[0])
        if not u: await send(st,line('464',n,':Password incorrect')); return
        st['userrow']=u; await finish_reg(st); return
    if cmd=='NICK':
        if not args: await send(st,line('431',n,':No nickname given')); return
        nick=args[0]
        if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^{}\|`]{1,30}',nick): await send(st,line('432',n,'%s :Erroneous nickname'%nick)); return
        if any(x is not st and x.get('nick','').lower()==nick.lower() for x in CLIENTS): await send(st,line('433',n,'%s :Nickname is already in use'%nick)); return
        old=st.get('nick'); st['nick']=nick
        if st.get('registered') and old: await send(st,':%s NICK :%s\r\n'%(prefix(dict(st,nick=old)),nick))
        elif st.get('userrow') is None and st.get('username') and not st.get('userrow'): await send(st,line('464',nick,':Password incorrect'))
        await finish_reg(st); return
    if cmd=='USER':
        if not args: await send(st,line('461',n,'USER :Not enough parameters')); return
        if st.get('registered'): await send(st,line('462',n,':You may not reregister')); return
        st['username']=args[0]; await finish_reg(st); return
    if cmd=='PING':
        await send(st,':huddle PONG huddle :%s\r\n'%(' '.join(args))); return
    if cmd=='PONG': return
    if cmd=='PRIVMSG':
        if not await registered(st):
            await send(st,line('451',n,':You have not registered')); return
        if len(args)<2:
            await send(st,line('461',n,'PRIVMSG :Not enough parameters')); return
        dest,text=args[0],args[1]
        if not dest.startswith('#'):
            await send(st,line('401',n,'%s :No such nick/channel'%dest)); return
        r=chan(dest)
        if not r or r['id'] not in st.get('joined',{}):
            await send(st,line('404',n,'%s :Cannot send to channel'%dest)); return
        if not text.strip():
            await send(st,line('412',n,':No text to send')); return
        mid=irc_post(r['id'],st['userrow']['id'],text)
        if mid is None:
            await send(st,line('404',n,'%s :Cannot send to channel'%dest)); return
        MESSAGE_SENDERS[mid]=(st,prefix(st)); WAKE.set(); return
    if cmd=='QUIT': st['closed']=True; return
    known={'JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'}
    if cmd not in known:
        await send(st,line('421',n,'%s :Unknown command'%cmd)); return
    if not await registered(st): await send(st,line('451',n,':You have not registered')); return
    if cmd in ('JOIN','TOPIC','MODE') and not args:
        await send(st,line('461',n,'%s :Not enough parameters'%cmd)); return
    if cmd=='JOIN':
        for nm in args[0].split(','):
            r=chan(nm)
            if not r: await send(st,line('403',n,'%s :No such channel'%nm)); continue
            uid=st['userrow']['id']; role=role_of(uid,r['workspace_id']); allowed=is_ch_member(uid,r['id']) or (not r['is_private'] and (role in ('owner','admin','member') or (role is None and r['join_mode']=='open')))
            if r['is_archived'] or (r['is_private'] and not is_ch_member(uid,r['id'])) or not allowed: await send(st,line('403',n,'%s :No such channel'%nm)); continue
            if not is_ch_member(uid,r['id']):
                with tx() as c:
                    t=now()
                    if role is None: c.execute('insert or ignore into members values(?,?,?,?)',(r['workspace_id'],uid,'member',t))
                    c.execute('insert into channel_members values(?,?,?)',(r['id'],uid,t)); emit(c,r['id'],'member.joined',{'user_id':uid,'user':user_obj(st['userrow'])})
            st.setdefault('joined',{})[r['id']]=nm
            await send(st,':%s JOIN %s\r\n'%(prefix(st),nm)); await names(st,r,nm)
        return
    if cmd=='NAMES':
        nm=args[0] if args else '*'; r=chan(nm)
        if r and r['id'] in st.get('joined',{}): await names(st,r,nm)
        else: await send(st,line('366',n,'%s :End of /NAMES list'%nm)); return
    if cmd=='WHO': await send(st,line('315',n,'%s :End of /WHO list'%args[0])); return
    if cmd=='LIST':
        c=db(); rows=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.is_dm=0 order by c.id').fetchall()
        await send(st,line('321',n,'Channel :Users Name'))
        for r in rows:
            if r['id'] in st.get('joined',{}):
                count=c.execute('select count(*) n from channel_members where channel_id=?',(r['id'],)).fetchone()['n']; await send(st,line('322',n,'#%s/%s %s :%s'%(r['slug'],r['name'],count,r['topic'])))
        c.close(); await send(st,line('323',n,':End of /LIST')); return
    nm=args[0]
    if cmd=='MODE' and not nm.startswith('#'):
        await send(st,line('221',n,'+i')); return
    r=chan(nm)
    if not r or r['id'] not in st.get('joined',{}): await send(st,line('403',n,'%s :No such channel'%nm)); return
    if cmd=='TOPIC':
        await send(st,line('332',n,'%s :%s'%(nm,r['topic'])) if r['topic'] else line('331',n,'%s :No topic is set'%nm)); return
    if cmd=='MODE':
        await send(st,line('324',n,'%s +nt'%nm) if nm.startswith('#') else line('221',n,'+i'))
async def client(reader,writer):
    st={'writer':writer,'joined':{},'closed':False}; CLIENTS.append(st)
    try:
        while not st['closed']:
            raw=await reader.readline()
            if not raw: break
            parsed=parse_line(raw.decode(errors='replace'))
            if parsed and parsed[0]: await handle(st,*parsed)
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        if st in CLIENTS: CLIENTS.remove(st)
        writer.close()
async def main():
    global PARENT
    srv=await asyncio.start_server(client,HOST,PORT,reuse_address=True)
    asyncio.create_task(irc_tail())
    async def guard():
        while True:
            await asyncio.sleep(.1)
            if os.getppid()!=PARENT: os._exit(0)
    asyncio.create_task(guard())
    async with srv: await srv.serve_forever()
if __name__=='__main__': asyncio.run(main())

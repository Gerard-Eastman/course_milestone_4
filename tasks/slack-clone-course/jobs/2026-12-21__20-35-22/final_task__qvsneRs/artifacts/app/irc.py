import asyncio,os,re,sys
from core import db,tx,now,as_id,role_of
CLIENTS=[]
def parse_line(line):
    line=line.rstrip('\r\n')
    if line.startswith(':'): line=line.split(' ',1)[1] if ' ' in line else ''
    if not line:return None,[]
    p=line.split(' ')
    cmd=p.pop(0).upper(); args=[]; i=0
    while i<len(p):
        if p[i].startswith(':'):
            args.append(' '.join(p[i:])[1:]); break
        if p[i]!='':args.append(p[i])
        i+=1
    return cmd,args
async def send(w,text): w.write((':huddle '+text+'\r\n').encode()); await w.drain()
def target(c): return c['nick'] or '*'
def find_channel(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,nm=name[1:].split('/',1); c=db()
    try:return c.execute('select ch.*,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,nm)).fetchone()
    finally:c.close()
async def names(w,ch,name,state):
    vals=[]
    for x in CLIENTS:
        if x.get('channel_id')==ch['id'] and x.get('registered'): vals.append(x['nick'])
    await send(w,f"353 {target(state)} = {name} :{' '.join(vals)}")
    await send(w,f"366 {target(state)} {name} :End of /NAMES list")
async def handle(r,w):
    c={'user':None,'nick':None,'user_name':'','registered':False,'channel_id':None,'joined':set(),'_writer':w}; CLIENTS.append(c)
    try:
        while True:
            raw=await r.readline()
            if not raw:break
            parsed=parse_line(raw.decode(errors='replace'))
            if not parsed:continue
            cmd,a=parsed; t=target(c)
            if cmd=='PASS':
                if c['registered']:
                    await send(w,f'462 {target(c)} :You may not reregister'); continue
                if not a: await send(w,'461 * PASS :Not enough parameters'); continue
                q=db()
                try:c['user']=q.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(a[0],)).fetchone()
                finally:q.close()
                if not c['user']: await send(w,'464 * :Password incorrect')
            elif cmd=='NICK':
                if not a: await send(w,'431 * :No nickname given'); continue
                n=a[0]
                if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\^{}|`]{1,30}',n): await send(w,f'432 {t} {n} :Erroneous nickname'); continue
                if any(x is not c and x.get('nick','').lower()==n.lower() for x in CLIENTS): await send(w,f'433 {t} {n} :Nickname is already in use'); continue
                old=c['nick']; c['nick']=n
                if c['registered']:
                    w.write(f':{old}!{c["user_name"]}@huddle NICK :{n}\r\n'.encode()); await w.drain()
            elif cmd=='USER':
                if c['registered']: await send(w,f'462 {t} :You may not reregister'); continue
                if not a: await send(w,f'461 {t} USER :Not enough parameters'); continue
                c['user_name']=a[0]
            elif cmd=='PING':
                await send(w,'PONG huddle :'+(a[0] if a else ''))
            elif cmd=='PONG': pass
            elif cmd=='QUIT': break
            elif cmd in ('JOIN','NAMES','WHO','LIST','TOPIC','MODE','PRIVMSG') and not c['registered']:
                await send(w,f'451 {t} :You have not registered'); continue
            elif cmd=='CAP' or cmd not in ('PASS','NICK','USER','PING','PONG','QUIT','JOIN','NAMES','WHO','LIST','TOPIC','MODE','PRIVMSG'):
                await send(w,f'421 {t} {cmd} :Unknown command')
            if not c['registered'] and not c['user'] and c['nick'] and c['user_name'] and cmd in ('NICK','USER'):
                await send(w,f'464 {c["nick"]} :Password incorrect')
            if not c['registered'] and c['user'] and c['nick'] and c['user_name']:
                c['registered']=True
                for line in [f'001 {c["nick"]} :Welcome to the Huddle IRC gateway {c["nick"]}!{c["user_name"]}@huddle',f'002 {c["nick"]} :Your host is huddle',f'003 {c["nick"]} :This server was created today',f'004 {c["nick"]} huddle huddle-1.0 o nt',f'005 {c["nick"]} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server',f'422 {c["nick"]} :MOTD File is missing']: await send(w,line)
            if cmd=='JOIN' and c['registered']:
                if not a: await send(w,f'461 {t} JOIN :Not enough parameters'); continue
                channel_names=[z for z in a[0].split(',') if z]
                q=db()
                try:
                    for name in channel_names:
                        ch=find_channel(name)
                        if not ch: await send(w,f'403 {t} {name} :No such channel'); continue
                        if ch['is_archived'] or (ch['is_private'] and not q.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],c['user']['id'])).fetchone()): await send(w,f'403 {t} {name} :No such channel'); continue
                        break
                    else: continue
                finally:
                    q.close()
                q=db()
                try:
                    ok=bool(q.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],c['user']['id'])).fetchone())
                    if not ok and not ch['is_private'] and (role_of(q,ch['workspace_id'],c['user']['id']) in ('owner','admin','member') or q.execute('select join_mode from workspaces where id=?',(ch['workspace_id'],)).fetchone()['join_mode']=='open'):
                        with tx(q):
                            if role_of(q,ch['workspace_id'],c['user']['id']) is None:
                                q.execute('insert or ignore into members values(?,?,?,?)',(ch['workspace_id'],c['user']['id'],'member',now()))
                            q.execute('insert into channel_members values(?,?,?)',(ch['id'],c['user']['id'],now()))
                            from core import emit,user_obj
                            emit(q,ch['id'],'member.joined',{'user_id':c['user']['id'],'user':user_obj(c['user'])})
                        ok=True
                finally:q.close()
                if not ok: await send(w,f'403 {t} {name} :No such channel'); continue
                c['channel_id']=ch['id']; c['joined'].add(ch['id']); w.write(f':{c["nick"]}!{c["user_name"]}@huddle JOIN {name}\r\n'.encode()); await w.drain(); await names(w,ch,name,c)
            elif cmd=='NAMES' and c['registered']:
                name=a[0] if a else '*'; ch=find_channel(name)
                if ch and ch['id'] in c.get('joined',set()): await names(w,ch,name,c)
                else: await send(w,f'366 {t} {name} :End of /NAMES list')
            elif cmd=='LIST':
                await send(w,f'321 {t} Channel :Users Name')
                q=db()
                try:
                    rows=q.execute('select ch.*,w.slug,(select count(*) from channel_members cm where cm.channel_id=ch.id) n from channels ch join workspaces w on w.id=ch.workspace_id where exists (select 1 from channel_members x where x.channel_id=ch.id and x.user_id=?) order by ch.id',(c['user']['id'],)).fetchall()
                    for row in rows: await send(w,f'322 {t} #{row["slug"]}/{row["name"]} {row["n"]} :{row["topic"]}')
                finally:q.close()
                await send(w,f'323 {t} :End of /LIST')
            elif cmd=='PRIVMSG':
                if len(a)<2: await send(w,f'411 {t} :No recipient given'); continue
                name,body=a[0],a[1]
                if not name.startswith('#'): await send(w,f'401 {t} {name} :No such nick/channel'); continue
                ch=find_channel(name)
                if not ch or ch['id'] not in c.get('joined',set()): await send(w,f'404 {t} {name} :No such channel'); continue
                q=db()
                try:
                    with tx(q):
                        eid=__import__('core').head(q,ch['id'])+1; tm=now()
                        q.execute('insert into messages(channel_id,author_id,body,parent_id,event_id,created_at,deleted) values(?,?,?,?,?,?,0)',(ch['id'],c['user']['id'],body,None,eid,tm))
                        mid=q.execute('select last_insert_rowid()').fetchone()[0]
                        mids=__import__('core').resolve_mentions(q,body,c['user']['id'],ch['id'],ch['workspace_id'])
                        for muid in mids: q.execute('insert into mentions(message_id,user_id) values(?,?)',(mid,muid))
                        mr=q.execute('select * from messages where id=?',(mid,)).fetchone()
                        __import__('core').emit(q,ch['id'],'message.created',{'message':__import__('core').message_obj(q,mr),'irc_nick':c['nick'],'irc_user':c['user_name']})
                finally:q.close()
            elif cmd=='WHO': await send(w,f'315 {t} {a[0] if a else "*"} :End of /WHO list')
            elif cmd=='MODE' and a and not a[0].startswith('#'): await send(w,f'221 {t} +i')
            elif cmd=='MODE' and a and find_channel(a[0]) and find_channel(a[0])['id'] in c.get('joined',set()): await send(w,f'324 {t} {a[0]} +nt')
            elif cmd=='MODE' and a and find_channel(a[0]): await send(w,f'403 {t} {a[0]} :No such channel')
            elif cmd=='TOPIC' and a:
                ch=find_channel(a[0])
                if ch and ch['id'] in c.get('joined',set()): await send(w,f'332 {t} {a[0]} :{ch["topic"]}' if ch['topic'] else f'331 {t} {a[0]} :No topic is set')
                else: await send(w,f'403 {t} {a[0]} :No such channel')
    finally:
        if c in CLIENTS: CLIENTS.remove(c)
        w.close()
        await w.wait_closed()
async def event_poll():
    q=db()
    try: seen=q.execute('select coalesce(max(seq),0) from events').fetchone()[0]
    finally: q.close()
    while True:
        await asyncio.sleep(.1)
        c=db()
        try:
            rows=c.execute("select seq,channel_id,payload from events where seq>? order by seq",(seen,)).fetchall()
            for row in rows:
                seen=row['seq']
                try:
                    import json
                    frame=json.loads(row['payload'])
                    if frame.get('type')!='message.created': continue
                    mr=frame.get('message') or {}
                    author=mr.get('author') or {}
                    body=mr.get('body','')
                    ch=c.execute('select ch.name,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where ch.id=?',(row['channel_id'],)).fetchone()
                    if not ch: continue
                    name='#'+ch['slug']+'/'+ch['name']
                    for client in list(CLIENTS):
                        if client.get('channel_id')==row['channel_id'] and client.get('registered'):
                            nick=frame.get('irc_nick') or author.get('username','user'); usr=frame.get('irc_user') or author.get('username','user')
                            for line in body.split('\\n'):
                                client['_writer'].write(f":{nick}!{usr}@huddle PRIVMSG {name} :{line}\r\n".encode())
                            await client['_writer'].drain()
                except Exception: pass
        finally: c.close()
async def main():
    s=await asyncio.start_server(handle,'0.0.0.0',6667,reuse_address=True)
    asyncio.create_task(event_poll())
    async with s: await s.serve_forever()
if __name__=='__main__': asyncio.run(main())

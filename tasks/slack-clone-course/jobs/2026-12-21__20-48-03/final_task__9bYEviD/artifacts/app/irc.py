import asyncio, os, sqlite3, re, json
from core import emit, now, user_obj, resolve_mentions
DB='/app/data/huddle.db'
CONNS=[]
def conn():
    c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; return c
def parse(line):
    line=line.rstrip('\r\n')
    if line.startswith(':') and ' ' in line: line=line.split(' ',1)[1]
    if not line: return '',[]
    p=line.split(' '); cmd=p.pop(0).upper(); out=[]; i=0
    while i<len(p):
        if p[i].startswith(':'): out.append(' '.join(p[i:])[1:]); break
        if p[i]!='': out.append(p[i])
        i+=1
    return cmd,out
def user_for(token):
    c=conn(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def find_channel(name):
    if not name.startswith('#') or '/' not in name: return None
    x=name[1:]; slug,chname=x.split('/',1)
    c=conn(); r=c.execute('SELECT c.*,w.slug,w.join_mode,w.owner_id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(slug,chname)).fetchone(); c.close(); return r
def member(c,cid,uid): return c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone() is not None
async def send(w,line): w.write((line+'\r\n').encode()); await w.drain()
async def names(w,state,name):
    vals=[]
    for x in list(CONNS):
        if name in x.get('joined',set()) and x.get('registered'): vals.append(x['nick'])
    await send(w,':huddle 353 %s = %s :%s'%(state['nick'],name,' '.join(vals)))
    await send(w,':huddle 366 %s %s :End of /NAMES list'%(state['nick'],name))
async def client(reader,w):
    st={'w':w,'nick':None,'user':None,'row':None,'registered':False,'joined':set()}; CONNS.append(st)
    async def err(code,rest,target=None): await send(w,':huddle %s %s %s'%(code,target or st['nick'] or '*',rest))
    async def register():
        if st['registered'] or not(st['row'] is not None and st['nick'] and st['user']): return
        st['registered']=True; n=st['nick']; u=st['user']
        await send(w,':huddle 001 %s :Welcome to the Huddle IRC gateway %s!%s@huddle'%(n,n,u))
        await send(w,':huddle 002 %s :Your host is huddle'%n)
        await send(w,':huddle 003 %s :This server was created today'%n)
        await send(w,':huddle 004 %s huddle huddle-1.0 o nt'%n)
        await send(w,':huddle 005 %s CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server'%n)
        await send(w,':huddle 422 %s :MOTD File is missing'%n)
    try:
        while not reader.at_eof():
            raw=await reader.readline()
            if not raw: break
            cmd,a=parse(raw.decode('utf-8','replace'))
            if not cmd: continue
            if cmd not in ('PASS','NICK','USER','PING','PONG','QUIT','JOIN','PRIVMSG','NAMES','WHO','LIST','TOPIC','MODE'):
                await err('421',cmd+' :Unknown command'); continue
            if cmd=='QUIT': break
            if cmd=='PING':
                await send(w,':huddle PONG huddle :'+(' '.join(a) if a else '')); continue
            if cmd=='PONG': continue
            if cmd=='PASS':
                if st['registered']: await err('462',':You may not reregister'); continue
                if not a: await err('461','PASS :Not enough parameters'); continue
                r=user_for(a[0])
                if r is None: await err('464',':Password incorrect')
                else: st['row']=r
                await register(); continue
            if cmd=='NICK':
                if st['registered']:
                    if not a: await err('431',':No nickname given'); continue
                    nn=a[0]
                    if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`\{\}\|]{1,30}',nn): await err('432',nn+' :Erroneous nickname'); continue
                    if any(x is not st and x.get('nick','').lower()==nn.lower() for x in CONNS): await err('433',nn+' :Nickname is already in use'); continue
                    old=st['nick']; st['nick']=nn; await send(w,':%s!%s@huddle NICK :%s'%(old,st['user'],nn)); continue
                if not a: await err('431',':No nickname given'); continue
                nn=a[0]
                if not re.fullmatch(r'[A-Za-z0-9_\-\[\]\\\^`\{\}\|]{1,30}',nn): await err('432',nn+' :Erroneous nickname'); continue
                if any(x is not st and x.get('nick','').lower()==nn.lower() for x in CONNS): await err('433',nn+' :Nickname is already in use'); continue
                st['nick']=nn
                if st['row'] is None and st['user']: await err('464',':Password incorrect')
                await register(); continue
            if cmd=='USER':
                if st['registered']: await err('462',':You may not reregister'); continue
                if not a: await err('461','USER :Not enough parameters'); continue
                st['user']=a[0]
                if st['row'] is None and st['nick']: await err('464',':Password incorrect')
                await register(); continue
            if not st['registered']:
                await err('451',':You have not registered'); continue
            if cmd=='JOIN':
                if not a: await err('461','JOIN :Not enough parameters'); continue
                for name in a[0].split(','):
                    ch=find_channel(name)
                    if ch is None: await err('403',name+' :No such channel'); continue
                    c=conn(); uid=st['row']['id']; ok=member(c,ch['id'],uid)
                    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],uid)).fetchone()
                    if not ok:
                        if ch['is_archived'] or ch['is_private'] or ch['join_mode']!='open' or (role and role['role']=='guest'):
                            c.close(); await err('403',name+' :No such channel'); continue
                        c.execute('BEGIN IMMEDIATE')
                        c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)',(ch['workspace_id'],uid,'member',now()))
                        c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)',(ch['id'],uid,now()))
                        if c.execute('SELECT changes()').fetchone()[0]:
                            emit(c,ch['id'],'member.joined',{'user_id':uid,'user':user_obj(st['row'])})
                        c.commit()
                    c.close(); st['joined'].add(name)
                    await send(w,':%s!%s@huddle JOIN %s'%(st['nick'],st['user'],name)); await names(w,st,name)
            elif cmd=='NAMES':
                name=a[0] if a else '*'
                if name in st['joined']: await names(w,st,name)
                else: await send(w,':huddle 366 %s %s :End of /NAMES list'%(st['nick'],name))
            elif cmd=='WHO':
                await send(w,':huddle 315 %s %s :End of /WHO list'%(st['nick'],a[0] if a else '*'))
            elif cmd=='LIST':
                await send(w,':huddle 321 %s Channel :Users Name'%st['nick'])
                c=conn()
                for name in sorted(st['joined']):
                    ch=find_channel(name)
                    if ch:
                        count=c.execute('SELECT COUNT(*) FROM channel_members WHERE channel_id=?',(ch['id'],)).fetchone()[0]
                        await send(w,':huddle 322 %s %s %s :%s'%(st['nick'],name,count,ch['topic']))
                c.close()
                await send(w,':huddle 323 %s :End of /LIST'%st['nick'])
            elif cmd=='MODE':
                if not a: await err('461','MODE :Not enough parameters')
                elif a[0].startswith('#') and a[0] in st['joined']: await send(w,':huddle 324 %s %s +nt'%(st['nick'],a[0]))
                elif a[0].startswith('#'): await err('403',a[0]+' :No such channel')
                else: await send(w,':huddle 221 %s +i'%st['nick'])
            elif cmd=='TOPIC':
                if not a: await err('461','TOPIC :Not enough parameters')
                elif a[0] not in st['joined']: await err('403',a[0]+' :No such channel')
                else:
                    ch=find_channel(a[0]); await send(w,':huddle %s %s %s'%(('331' if not ch['topic'] else '332'),st['nick'],a[0]+' :'+(ch['topic'] or 'No topic is set')))
            elif cmd=='PRIVMSG':
                if len(a)<2:
                    await err('461','PRIVMSG :Not enough parameters'); continue
                target=a[0]; body=a[1]
                if not body.strip():
                    await err('412',':No text to send'); continue
                if not target.startswith('#'):
                    await err('401',target+' :No such nick/channel'); continue
                if target not in st['joined']:
                    await err('404',target+' :No such channel'); continue
                ch=find_channel(target)
                if ch is None or ch['is_archived']:
                    await err('404',target+' :No such channel'); continue
                c=conn()
                try:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)',(ch['id'],st['row']['id'],body,None,now()))
                    mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
                    mention_ids=resolve_mentions(c,body,ch,st['row']['id'])
                    for muid in mention_ids: c.execute('INSERT INTO mentions(message_id,user_id) VALUES(?,?)',(mid,muid))
                    msg={'id':int(mid),'channel_id':int(ch['id']),'author_id':int(st['row']['id']),'author':user_obj(st['row']),'body':body,'parent_id':None,'reply_count':0,'created_at':c.execute('SELECT created_at FROM messages WHERE id=?',(mid,)).fetchone()[0],'edited_at':None,'files':[],'reactions':[],'mentions':mention_ids}
                    ev=emit(c,ch['id'],'message.created',{'message':msg,'irc_nick':st['nick'],'irc_user':st['user']})
                    c.execute('UPDATE messages SET event_id=? WHERE id=?',(ev['event_id'],mid))
                    c.commit()
                except Exception:
                    c.rollback(); raise
                finally: c.close()
    finally:
        try:
            CONNS.remove(st)
        except ValueError:
            pass
        w.close()
        try:
            await w.wait_closed()
        except Exception:
            pass
async def broadcast_events():
    c0=conn()
    pos=c0.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
    c0.close()
    while True:
        try:
            c=conn()
            rows=c.execute('SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq',(pos,)).fetchall()
            for row in rows:
                pos=row['seq']
                data=json.loads(row['payload'])
                if data.get('type')!='message.created': continue
                m=data.get('message') or {}
                author=m.get('author') or {}
                ch=c.execute('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(row['channel_id'],)).fetchone()
                if not ch: continue
                name='#%s/%s'%(ch['slug'],ch['name'])
                body=m.get('body','')
                nick=author.get('username','user'); user=author.get('username','user')
                if data.get('irc_nick'):
                    nick=data.get('irc_nick')
                    user=data.get('irc_user') or user
                sender=None
                if data.get('irc_nick'):
                    for peer in list(CONNS):
                        if peer.get('nick')==data.get('irc_nick') and peer.get('user')==data.get('irc_user'):
                            sender=peer
                            break
                for part in body.split(chr(10)):
                    part=part.rstrip(chr(13))
                    if not part: continue
                    line=':%s!%s@huddle PRIVMSG %s :%s'%(nick,user,name,part)
                    for st in list(CONNS):
                        if st is not sender and st.get('registered') and name in st.get('joined',()):
                            try: await send(st['w'],line)
                            except Exception: pass
            c.close()
        except Exception: pass
        await asyncio.sleep(.05)
async def accept_client(reader,writer):
    await client(reader,writer)
async def main():
    asyncio.create_task(broadcast_events())
    s=await asyncio.start_server(accept_client,'0.0.0.0',6667,reuse_address=True)
    async with s:
        await s.serve_forever()
asyncio.run(main())

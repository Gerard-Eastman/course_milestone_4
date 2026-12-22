import asyncio, os, re, signal, json
from core import db, tx, now, emit, role_of, is_ch_member, user_obj, can_access, head, message_obj, resolve_mentions

HOST="0.0.0.0"
PORT=6667
connections=set()
nicks={}
message_senders={}
WAKE=asyncio.Event()
parent=os.getppid()



def irc_post(channel_id,user_id,body):
    c=db()
    try:
        ch=c.execute("SELECT * FROM channels WHERE id=?",(channel_id,)).fetchone()
        if not ch or ch["is_archived"] or not can_access(c,channel_id,user_id):
            c.close(); return None
        with tx(c):
            t=now()
            x=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(channel_id,user_id,body,None,t))
            mid=x.lastrowid
            for mention_user in resolve_mentions(c,body,channel_id,user_id):
                c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_user))
            r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
            frame=emit(c,channel_id,"message.created",{"message":message_obj(c,r)})
            c.execute("UPDATE messages SET event_id=? WHERE id=?",(frame["event_id"],mid))
            r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
            frame["message"]=message_obj(c,r)
            c.execute("UPDATE events SET payload=? WHERE channel_id=? AND event_id=?",(json.dumps(frame,separators=(",",":")),channel_id,frame["event_id"]))
        c.close()
        return mid
    except Exception:
        c.close()
        raise

async def deliver(row):
    try:
        frame=json.loads(row["payload"])
        if frame.get("type")!="message.created": return
        m=frame.get("message") or {}
        mid=int(m.get("id"))
        sender,prefix=message_senders.pop(mid,(None,None))
        if prefix is None:
            c=db()
            u=c.execute("SELECT username FROM users WHERE id=?",(m.get("author_id"),)).fetchone()
            prefix=(u["username"] if u else "unknown")+"!"+(u["username"] if u else "unknown")+"@huddle"
            c.close()
        c=db()
        ch=c.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ch.id=?",(row["channel_id"],)).fetchone()
        c.close()
        if not ch: return
        name="#"+ch["slug"]+"/"+ch["name"]
        body=m.get("body","")
        for conn in list(connections):
            if conn is sender or int(row["channel_id"]) not in conn.joined: continue
            for line in body.split("\n"):
                line=line.replace("\r","")
                if line:
                    await send(conn,":%s PRIVMSG %s :%s"%(prefix,name,line))
    except Exception:
        return

async def irc_tail_loop():
    c=db()
    pos=int(c.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"])
    c.close()
    while True:
        try:
            try: await asyncio.wait_for(WAKE.wait(),0.1)
            except asyncio.TimeoutError: pass
            WAKE.clear()
            c=db()
            rows=c.execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq LIMIT 1000",(pos,)).fetchall()
            c.close()
            for row in rows:
                pos=int(row["seq"])
                if row["channel_id"]!=0:
                    await deliver(row)
        except asyncio.CancelledError: raise
        except Exception:
            await asyncio.sleep(0.1)

def parse_line(line):
    line=line.rstrip("\r\n")
    if not line: return None,[]
    if line.startswith(":") and " " in line:
        line=line.split(" ",1)[1]
    parts=[]; rest=line
    while rest:
        if rest.startswith(":"):
            parts.append(rest[1:]); break
        if " " in rest:
            a,rest=rest.split(" ",1)
            if a: parts.append(a)
            rest=rest.lstrip()
        else:
            parts.append(rest); break
    return (parts[0].upper(),parts[1:]) if parts else None

async def send(c,s):
    try:
        c.writer.write((s+"\r\n").encode()); await c.writer.drain()
    except Exception: pass

def target(c):
    return c.nick or "*"

async def numeric(c,code,text):
    await send(c,":huddle %s %s %s"%(code,target(c),text))

def find_channel(name):
    if not isinstance(name,str) or not name.startswith("#") or "/" not in name[1:]:
        return None
    slug,cn=name[1:].split("/",1)
    if not slug or not cn: return None
    c=db()
    r=c.execute("SELECT ch.*,w.slug,w.join_mode,w.owner_id FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=? AND ch.is_dm=0",(slug,cn)).fetchone()
    c.close()
    return r

def irc_name(r):
    return "#"+r["slug"]+"/"+r["name"]

async def names_reply(c,r,name):
    vals=[]
    for x in list(connections):
        if r["id"] in x.joined and x.nick:
            vals.append(x.nick)
    await numeric(c,"353","= %s :%s"%(name," ".join(vals)))
    await numeric(c,"366","%s :End of /NAMES list"%name)

async def try_register(c):
    if c.registered: return
    if c.user and c.nick and c.account:
        c.registered=True
        await numeric(c,"001",":Welcome to the Huddle IRC gateway %s!%s@huddle"%(c.nick,c.user))
        await numeric(c,"002",":Your host is huddle")
        await numeric(c,"003",":This server was created today")
        await numeric(c,"004","huddle huddle-1.0 o nt")
        await numeric(c,"005","CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server")
        await numeric(c,"422",":MOTD File is missing")

async def irc_join(c,names):
    for name in names.split(","):
        r=find_channel(name)
        if not r:
            await numeric(c,"403","%s :No such channel"%name); continue
        if r["is_archived"] or r["is_private"] or r["is_dm"]:
            await numeric(c,"403","%s :No such channel"%name); continue
        d=db(); role=role_of(d,r["workspace_id"],c.account["id"])
        allowed=role in ("owner","admin","member") or (not role and r["join_mode"]=="open")
        if not allowed:
            d.close(); await numeric(c,"403","%s :No such channel"%name); continue
        if not role:
            with tx(d):
                t=now(); d.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(r["workspace_id"],c.account["id"],"member",t))
        if not is_ch_member(d,r["id"],c.account["id"]):
            with tx(d):
                d.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(r["id"],c.account["id"],now()))
                emit(d,r["id"],"member.joined",{"user_id":c.account["id"],"user":user_obj(c.account)})
        d.close()
        c.joined[r["id"]]=name
        await send(c,":%s!%s@huddle JOIN %s"%(c.nick,c.user,name))
        await names_reply(c,r,name)

async def dispatch(c,cmd,args):
    if cmd=="PASS":
        if c.registered:
            await numeric(c,"462",":You may not reregister"); return
        if not args:
            await numeric(c,"461","PASS :Not enough parameters"); return
        d=db(); r=d.execute("SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?",(args[0],)).fetchone(); d.close()
        if not r: await numeric(c,"464",":Password incorrect")
        else: c.account=r
        await try_register(c); return
    if cmd=="NICK":
        if not args: await numeric(c,"431",":No nickname given"); return
        n=args[0]
        allowed="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-[]\\^{}|`"
        if not (1<=len(n)<=30 and all(ch in allowed for ch in n)):
            await numeric(c,"432","%s :Erroneous nickname"%n); return
        old=c.nick
        if old and old.lower()!=n.lower() and old.lower() in nicks: nicks.pop(old.lower(),None)
        if n.lower() in nicks and nicks[n.lower()] is not c:
            await numeric(c,"433","%s :Nickname is already in use"%n); return
        if c.registered:
            await send(c,":%s!%s@huddle NICK :%s"%(c.nick,c.user,n))
        c.nick=n; nicks[n.lower()]=c
        if c.user and not c.account:
            await numeric(c,"464",":Password incorrect")
        await try_register(c); return
    if cmd=="USER":
        if c.registered: await numeric(c,"462",":You may not reregister"); return
        if not args: await numeric(c,"461","USER :Not enough parameters"); return
        c.user=args[0]
        if c.nick and not c.account:
            await numeric(c,"464",":Password incorrect")
        await try_register(c); return
    if cmd=="PING":
        await send(c,":huddle PONG huddle :%s"%(args[-1] if args else "")); return
    if cmd in ("PONG",): return
    if cmd=="QUIT": raise EOFError()
    if cmd not in ("JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"):
        await numeric(c,"421","%s :Unknown command"%cmd); return
    if not c.registered:
        await numeric(c,"451",":You have not registered"); return
    if cmd=="JOIN":
        if not args: await numeric(c,"461","JOIN :Not enough parameters")
        else: await irc_join(c,args[0])
    elif cmd=="NAMES":
        if not args:
            await numeric(c,"366","* :End of /NAMES list"); return
        r=find_channel(args[0])
        if not r or r["id"] not in c.joined:
            await numeric(c,"366","%s :End of /NAMES list"%args[0])
        else: await names_reply(c,r,args[0])
    elif cmd=="WHO":
        await numeric(c,"315","%s :End of /WHO list"%(args[0] if args else "*"))
    elif cmd=="LIST":
        await numeric(c,"321","Channel :Users Name")
        d=db()
        rows=d.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id JOIN channel_members cm ON cm.channel_id=ch.id WHERE cm.user_id=? ORDER BY ch.id",(c.account["id"],)).fetchall()
        for r in rows:
            cnt=d.execute("SELECT COUNT(*) n FROM channel_members WHERE channel_id=?",(r["id"],)).fetchone()["n"]
            await numeric(c,"322","%s %s :%s"%(irc_name(r),cnt,r["topic"] or ""))
        d.close(); await numeric(c,"323",":End of /LIST")
    elif cmd=="TOPIC":
        if not args: await numeric(c,"461","TOPIC :Not enough parameters"); return
        r=find_channel(args[0])
        if not r or r["id"] not in c.joined: await numeric(c,"403","%s :No such channel"%args[0])
        elif r["topic"]: await numeric(c,"332","%s :%s"%(args[0],r["topic"]))
        else: await numeric(c,"331","%s :No topic is set"%args[0])
    elif cmd=="PRIVMSG":
        if len(args)<2:
            await numeric(c,"461","PRIVMSG :Not enough parameters"); return
        name,text=args[0],args[1]
        if not text.strip():
            await numeric(c,"412",":No text to send"); return
        if not name.startswith("#"):
            await numeric(c,"401","%s :No such nick/channel"%name); return
        r=find_channel(name)
        if not r or r["id"] not in c.joined:
            await numeric(c,"404","%s :Cannot send to channel"%name); return
        mid=irc_post(r["id"],c.account["id"],text)
        if mid is None:
            await numeric(c,"404","%s :Cannot send to channel"%name); return
        message_senders[mid]=(c,"%s!%s@huddle"%(c.nick,c.user))
        WAKE.set()
    elif cmd=="MODE":
        if not args: await numeric(c,"461","MODE :Not enough parameters"); return
        if args[0].startswith("#"):
            r=find_channel(args[0])
            if not r or r["id"] not in c.joined: await numeric(c,"403","%s :No such channel"%args[0])
            else: await numeric(c,"324","%s +nt"%args[0])
        else: await numeric(c,"221","+i")

async def handle_client(reader,writer):
    c=type("IRCClient",(),{})()
    c.reader=reader; c.writer=writer; c.account=None; c.nick=None; c.user=None; c.registered=False; c.joined={}
    connections.add(c)
    try:
        while True:
            line=await reader.readline()
            if not line: break
            parsed=parse_line(line.decode(errors="replace"))
            if parsed:
                try: await dispatch(c,parsed[0],parsed[1])
                except EOFError: break
    finally:
        connections.discard(c)
        if c.nick: nicks.pop(c.nick.lower(),None)
        writer.close()
        try: await writer.wait_closed()
        except Exception: pass

async def parent_watch():
    while True:
        await asyncio.sleep(.1)
        if os.getppid()!=parent: os._exit(0)

async def main():
    asyncio.create_task(parent_watch())
    asyncio.create_task(irc_tail_loop())
    server=await asyncio.start_server(handle_client,HOST,PORT,reuse_address=True)
    async with server: await server.serve_forever()

if __name__=="__main__":
    asyncio.run(main())

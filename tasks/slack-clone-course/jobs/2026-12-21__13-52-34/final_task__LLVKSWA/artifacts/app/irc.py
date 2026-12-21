import asyncio, os, signal
from core import db, tx, now, role_of, is_ch_member, emit, user_obj, can_access, message_obj, resolve_mentions, head
HOST="0.0.0.0"; PORT=6667
CONNS=set()
WAKE=asyncio.Event()
SENDS={}
PARENT=os.getppid()
def parse_line(line):
    line=line.rstrip("\r\n")
    if line.startswith(":") and " " in line: line=line.split(" ",1)[1]
    if " :" in line:
        a,b=line.split(" :",1); parts=a.split(); parts.append(b)
    else: parts=line.split()
    return (parts[0].upper(),parts[1:]) if parts else (None,[])
def target(c): return c.nick or "*"
async def send(c,line):
    try: c.writer.write((line+"\r\n").encode()); await c.writer.drain()
    except Exception: pass
async def numeric(c,code,rest):
    await send(c,f":huddle {code} {target(c)} {rest}")
def prefix(c): return f"{c.nick}!{c.user}@huddle"
def find_channel(name):
    if not isinstance(name,str) or not name.startswith("#") or "/" not in name[1:]: return None
    slug,nm=name[1:].split("/",1)
    return db().execute("SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0",(slug,nm)).fetchone()
def names(c,chname):
    ch=find_channel(chname)
    if not ch or ch["id"] not in c.joined: return []
    rows=db().execute("SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid",(ch["id"],)).fetchall()
    out=[]
    for r in rows:
        for x in CONNS:
            if x.nick and x.user_id==r["user_id"] and x.joined.get(ch["id"])==chname: out.append(x.nick)
    return out
async def registration(c):
    if c.registered or not c.user_id or not c.nick or not c.user: return
    c.registered=True; n=c.nick
    await send(c,f":huddle 001 {n} :Welcome to the Huddle IRC gateway {n}!{c.user}@huddle")
    await send(c,f":huddle 002 {n} :Your host is huddle")
    await send(c,f":huddle 003 {n} :This server was created today")
    await send(c,f":huddle 004 {n} huddle huddle-1.0 o nt")
    await send(c,f":huddle 005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server")
    await send(c,f":huddle 422 {n} :MOTD File is missing")
async def names_reply(c,name,ch=None):
    if ch is None: ch=find_channel(name)
    if ch and ch["id"] in c.joined:
        ns=names(c,name)
        await send(c,f":huddle 353 {target(c)} = {name} :{' '.join(ns)}")
    await send(c,f":huddle 366 {target(c)} {name or '*'} :End of /NAMES list")
async def join_one(c,name):
    ch=find_channel(name)
    if not ch: return await numeric(c,"403",f"{name} :No such channel")
    if ch["is_archived"] or ch["is_private"] or ch["is_dm"]: return await numeric(c,"403",f"{name} :No such channel")
    w=db().execute("SELECT * FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
    role=role_of(c.user_id,w["id"])
    if role=="guest" or (not role and w["join_mode"]!="open"): return await numeric(c,"403",f"{name} :No such channel")
    if not role:
        with tx() as x: x.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],c.user_id,"member",now()))
    if not is_ch_member(c.user_id,ch["id"]):
        with tx() as x:
            x.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],c.user_id,now()))
            emit(x,ch["id"],"member.joined",{"user_id":c.user_id,"user":user_obj(db().execute("SELECT * FROM users WHERE id=?",(c.user_id,)).fetchone())})
    c.joined[ch["id"]]=name
    await send(c,f":{prefix(c)} JOIN {name}")
    await names_reply(c,name,ch)

def irc_post(chid, uid, body, conn):
    ch=db().execute("SELECT * FROM channels WHERE id=?",(chid,)).fetchone()
    if not ch or ch["is_archived"] or not can_access(uid,chid): return None
    with tx() as c:
        cur=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(chid,uid,body,None,now()))
        mid=cur.lastrowid
        for x in resolve_mentions(body,chid,uid):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,x))
        m=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        frame=emit(c,chid,"message.created",{"message":message_obj(m)})
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(frame["event_id"],mid))
    SENDS[mid]=(conn,f"{conn.nick}!{conn.user}@huddle")
    WAKE.set()
    return mid
async def deliver(row):
    try: frame=__import__("json").loads(row["payload"])
    except Exception: return
    if frame.get("type")!="message.created": return
    msg=frame.get("message") or {}; mid=msg.get("id"); source,prefix=SENDS.pop(mid,(None,None))
    if not prefix:
        u=db().execute("SELECT username FROM users WHERE id=?",(msg.get("author_id"),)).fetchone()
        if not u:return
        prefix=f"{u['username']}!{u['username']}@huddle"
    ch=db().execute("SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?",(row["channel_id"],)).fetchone()
    if not ch:return
    name=f"#{ch['slug']}/{ch['name']}"
    for c in list(CONNS):
        if c is source or not getattr(c,"registered",False) or row["channel_id"] not in c.joined: continue
        for line in str(msg.get("body","")).split("\n"):
            line=line.replace("\r","")
            if line: await send(c,f":{prefix} PRIVMSG {name} :{line}")
async def irc_tail():
    pos=db().execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]
    while True:
        try:
            try: await asyncio.wait_for(WAKE.wait(),.1)
            except asyncio.TimeoutError: pass
            WAKE.clear()
            rows=db().execute("SELECT seq,channel_id,event_id,kind,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall()
            for row in rows:
                pos=row["seq"]
                if row["kind"]=="message.created": await deliver(row)
        except Exception as exc:
            try:
                with open("/tmp/huddle-irc-tail.log","a") as log:
                    import traceback
                    log.write(repr(exc)+"\\n")
                    traceback.print_exc(file=log)
            except Exception:
                pass
async def dispatch(c,cmd,args):
    if cmd=="PASS":
        if c.registered: return await numeric(c,"462",f"{c.nick} :You may not reregister")
        if not args: return await numeric(c,"461","PASS :Not enough parameters")
        r=db().execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(args[0],)).fetchone()
        if not r: return await numeric(c,"464","* :Password incorrect")
        c.user_id=r["id"]; return await registration(c)
    if cmd=="NICK":
        if c.registered:
            if not args: return await numeric(c,"431",":No nickname given")
            nn=args[0]
            if not all(x.isalnum() or x in "_-[]\\^{}|`" for x in nn) or not 1<=len(nn)<=30: return await numeric(c,"432",f"{target(c)} {nn} :Erroneous nickname")
            if any(x is not c and x.nick and x.nick.lower()==nn.lower() for x in CONNS): return await numeric(c,"433",f"{nn} :Nickname is already in use")
            old=c.nick; c.nick=nn; return await send(c,f":{old}!{c.user}@huddle NICK :{nn}")
        if not args: return await numeric(c,"431",":No nickname given")
        nn=args[0]
        if not all(x.isalnum() or x in "_-[]\\^{}|`" for x in nn) or not 1<=len(nn)<=30: return await numeric(c,"432",f"{target(c)} {nn} :Erroneous nickname")
        if any(x is not c and x.nick and x.nick.lower()==nn.lower() for x in CONNS): return await numeric(c,"433",f"{nn} :Nickname is already in use")
        c.nick=nn
        if c.user_id is None and c.user: await numeric(c,"464",f"{c.nick} :Password incorrect")
        return await registration(c)
    if cmd=="USER":
        if c.registered: return await numeric(c,"462",f"{c.nick} :You may not reregister")
        if not args: return await numeric(c,"461","USER :Not enough parameters")
        c.user=args[0]
        if c.user_id is None and c.nick: await numeric(c,"464",f"{c.nick} :Password incorrect")
        return await registration(c)
    if cmd=="PING": return await send(c,f":huddle PONG huddle :{args[-1] if args else ''}")
    if cmd=="PONG": return
    if cmd=="QUIT": raise ConnectionError()
    known={"JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"}
    if cmd not in known: return await numeric(c,"421",f"{cmd} :Unknown command")
    if not c.registered: return await numeric(c,"451",":You have not registered")
    if cmd=="PRIVMSG":
        if len(args)<2: return await numeric(c,"461","PRIVMSG :Not enough parameters")
        dest,text=args[0],args[1]
        if not text.strip(): return await numeric(c,"412",":No text to send")
        if not dest.startswith("#"): return await numeric(c,"401",f"{dest} :No such nick/channel")
        ch=find_channel(dest)
        if not ch or ch["id"] not in c.joined: return await numeric(c,"404",f"{dest} :Cannot send to channel")
        if irc_post(ch["id"],c.user_id,text,c) is None: return await numeric(c,"404",f"{dest} :Cannot send to channel")
        return
    if cmd=="JOIN":
        if not args: return await numeric(c,"461","JOIN :Not enough parameters")
        for name in args[0].split(","): await join_one(c,name)
    elif cmd=="NAMES":
        if not args: return await names_reply(c,"*")
        await names_reply(c,args[0])
    elif cmd=="WHO":
        await numeric(c,"315",f"{args[0] if args else '*'} :End of /WHO list")
    elif cmd=="LIST":
        await numeric(c,"321","Channel :Users Name")
        for x in db().execute("SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.is_dm=0 ORDER BY c.id").fetchall():
            if x["id"] in c.joined:
                n=db().execute("SELECT COUNT(*) n FROM channel_members WHERE channel_id=?",(x["id"],)).fetchone()["n"]
                await numeric(c,"322",f"#{x['slug']}/{x['name']} {n} :{x['topic']}")
        await numeric(c,"323",":End of /LIST")
    elif cmd=="TOPIC":
        if not args: return await numeric(c,"461","TOPIC :Not enough parameters")
        ch=find_channel(args[0])
        if not ch or ch["id"] not in c.joined: return await numeric(c,"403",f"{args[0]} :No such channel")
        await numeric(c,"331",f"{args[0]} :No topic is set") if not ch["topic"] else await numeric(c,"332",f"{args[0]} :{ch['topic']}")
    elif cmd=="MODE":
        if not args: return await numeric(c,"461","MODE :Not enough parameters")
        if args[0].startswith("#"):
            ch=find_channel(args[0])
            if not ch or ch["id"] not in c.joined: return await numeric(c,"403",f"{args[0]} :No such channel")
            await numeric(c,"324",f"{args[0]} +nt")
        else: await numeric(c,"221","+i")
    else:
        await numeric(c,"421",f"{cmd} :Unknown command")
async def handle(reader,writer):
    c=type("C",(),{})(); c.reader=reader; c.writer=writer; c.nick=None; c.user=None; c.user_id=None; c.registered=False; c.joined={}
    CONNS.add(c)
    try:
        while True:
            line=await reader.readline()
            if not line: break
            cmd,args=parse_line(line.decode(errors="replace"))
            if cmd:
                try: await dispatch(c,cmd,args)
                except ConnectionError: break
    finally:
        CONNS.discard(c); writer.close(); await writer.wait_closed()
async def parent_watch():
    while True:
        if os.getppid()!=PARENT: os._exit(0)
        await asyncio.sleep(.1)
async def main():
    asyncio.create_task(parent_watch())
    asyncio.create_task(irc_tail())
    srv=await asyncio.start_server(handle,HOST,PORT,reuse_address=True)
    async with srv: await srv.serve_forever()
if __name__=="__main__": asyncio.run(main())

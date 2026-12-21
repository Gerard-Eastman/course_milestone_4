import asyncio, os, re, json
from core import _CONN, tx, now, role_of, is_ch_member, get_channel, emit, user_obj
clients=set()
message_sources={}
wake=asyncio.Event()
def parse_line(line):
    line=line.rstrip("\r\n")
    if not line:return ("",[])
    if line.startswith(":"):
        line=line.split(" ",1)[1] if " " in line else ""
    parts=[]; pre=line.split(" :",1)
    words=pre[0].split()
    if len(pre)>1: words.append(pre[1])
    if not words:return ("",[])
    return words[0].upper(),words[1:]
def target(c):return c.nick or "*"
def reply(c,code,text):
    return f":huddle {code} {target(c)} {text}\r\n"
def chan_name(row):
    w=_CONN.execute("SELECT slug FROM workspaces WHERE id=?",(row["workspace_id"],)).fetchone()
    return "#%s/%s"%(w["slug"],row["name"])
def find_channel(name):
    if not isinstance(name,str) or not name.startswith("#") or "/" not in name[1:]: return None
    slug,n=name[1:].split("/",1)
    return _CONN.execute("SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?",(slug,n)).fetchone()
def prefix(c):return f":{c.nick}!{c.user}@huddle"
async def send(c,s):
    try:c.writer.write(s.encode()); await c.writer.drain()
    except Exception:pass
async def names(c,row):
    vals=[]
    for x in clients:
        if row["id"] in x.joined and x.nick: vals.append(x.nick)
    return " ".join(vals)
async def registered(c):
    if not c.registered:
        await send(c,reply(c,"451",":You have not registered")); return False
    return True
async def tryreg(c):
    if not c.registered and not c.uid and c.nick and c.user:
        await send(c,reply(c,"464",":Password incorrect"))
        return
    if not c.registered and c.uid and c.nick and c.user:
        c.registered=True
        n=c.nick
        for code,text in [("001",f":Welcome to the Huddle IRC gateway {n}!{c.user}@huddle"),("002",":Your host is huddle"),("003",":This server was created today"),("004","huddle huddle-1.0 o nt"),("005","CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server"),("422",":MOTD File is missing")]:
            await send(c,reply(c,code,text))
async def join(c,arg):
    row=find_channel(arg)
    if not row or row["is_archived"] or row["is_private"] or row["is_dm"] or (role_of(c.uid,row["workspace_id"])=="guest"): 
        await send(c,reply(c,"403",f"{arg} :No such channel")); return
    if not role_of(c.uid,row["workspace_id"]):
        w=_CONN.execute("SELECT * FROM workspaces WHERE id=?",(row["workspace_id"],)).fetchone()
        if w["join_mode"]!="open": await send(c,reply(c,"403",f"{arg} :No such channel")); return
        with tx() as db: db.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(w["id"],c.uid,"member",now()))
    if not is_ch_member(c.uid,row["id"]):
        with tx() as db:
            db.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(row["id"],c.uid,now()))
            emit(db,row["id"],"member.joined",{"user_id":c.uid,"user":user_obj(_CONN.execute("SELECT * FROM users WHERE id=?",(c.uid,)).fetchone())})
    c.joined[row["id"]]=arg
    await send(c,f"{prefix(c)} JOIN {arg}\r\n")
    await send(c,reply(c,"353",f"= {arg} :{await names(c,row)}"))
    await send(c,reply(c,"366",f"{arg} :End of /NAMES list"))

def irc_post(cid, uid, body):
    c=get_channel(cid)
    if not c or c["is_archived"] or not __import__("core").can_access(uid,cid):
        return None
    with tx() as db:
        db.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)",(cid,uid,body,None,now()))
        mid=db.execute("SELECT last_insert_rowid()").fetchone()[0]
        for mentioned in __import__("core").resolve_mentions(body,cid,uid):
            db.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
        row=db.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        eid,frame=emit(db,cid,"message.created",{"message":__import__("core").message_obj(row)})
        db.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
    wake.set()
    return mid

async def deliver(row):
    try:
        frame=json.loads(row["payload"])
        if frame.get("type")!="message.created": return
        mid=frame.get("message",{}).get("id")
        source=message_sources.pop(mid,None)
        m=frame.get("message",{})
        if source:
            source_conn,prefix_text=source
        else:
            u=m.get("author") or {}
            prefix_text=f"{u.get('username','')}!{u.get('username','')}@huddle"
            source_conn=None
        c=get_channel(row["channel_id"])
        if not c: return
        name=chan_name(c)
        body=m.get("body","")
        for conn in list(clients):
            if not conn.registered or row["channel_id"] not in conn.joined or conn is source_conn:
                continue
            for line in body.split("\n"):
                line=line.replace("\r","")
                if line.strip():
                    await send(conn,f":{prefix_text} PRIVMSG {name} :{line}\r\n")
    except Exception:
        pass

async def tail_loop():
    r=_CONN.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()
    pos=int(r["n"])
    while True:
        try:
            await asyncio.wait_for(wake.wait(),timeout=.1)
        except asyncio.TimeoutError:
            pass
        wake.clear()
        rows=_CONN.execute("SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall()
        for row in rows:
            pos=row["seq"]
            await deliver(row)
async def dispatch(c,cmd,args):
    if cmd=="PASS":
        if c.registered: await send(c,reply(c,"462",":You may not reregister")); return
        if not args: await send(c,":huddle 461 * PASS :Not enough parameters\r\n"); return
        r=_CONN.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(args[0],)).fetchone()
        if not r: await send(c,":huddle 464 * :Password incorrect\r\n")
        else:c.uid=r["id"]
        await tryreg(c); return
    if cmd=="NICK":
        if not args: await send(c,reply(c,"431",":No nickname given")); return
        n=args[0]
        if not re.fullmatch(r"[A-Za-z0-9_\-\[\]\\\^\{\}\|`]{1,30}",n): await send(c,reply(c,"432",f"{n} :Erroneous nickname")); return
        if any(x is not c and x.nick and x.nick.lower()==n.lower() for x in clients): await send(c,reply(c,"433",f"{n} :Nickname is already in use")); return
        old=c.nick;c.nick=n
        if c.registered and old: await send(c,f":{old}!{c.user}@huddle NICK :{n}\r\n")
        await tryreg(c); return
    if cmd=="USER":
        if c.registered: await send(c,reply(c,"462",":You may not reregister")); return
        if not args: await send(c,reply(c,"461","USER :Not enough parameters")); return
        c.user=args[0]; await tryreg(c); return
    if cmd=="PING":
        await send(c,":huddle PONG huddle :"+(args[0] if args else "")+"\r\n"); return
    if cmd in ("PONG",):return
    if cmd=="QUIT": c.closed=True; return
    if cmd not in ("JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"):
        await send(c,reply(c,"421",f"{cmd} :Unknown command")); return
    if not await registered(c):return
    if cmd in ("JOIN","TOPIC","MODE") and not args:
        await send(c,reply(c,"461",f"{cmd} :Not enough parameters")); return
    if cmd=="JOIN":
        for x in args[0].split(","): await join(c,x)
    elif cmd=="PRIVMSG":
        if len(args)<2:
            await send(c,reply(c,"461","PRIVMSG :Not enough parameters")); return
        name,text=args[0],args[1]
        if not name.startswith("#"):
            await send(c,reply(c,"401",f"{name} :No such nick/channel")); return
        row=find_channel(name)
        if not row or row["id"] not in c.joined:
            await send(c,reply(c,"404",f"{name} :Cannot send to channel")); return
        if not text.strip():
            await send(c,reply(c,"412",":No text to send")); return
        if row["is_archived"] or not __import__("core").can_access(c.uid,row["id"]):
            await send(c,reply(c,"404",f"{name} :Cannot send to channel")); return
        mid=irc_post(row["id"],c.uid,text)
        if mid is not None:
            message_sources[mid]=(c,f"{c.nick}!{c.user}@huddle")
    elif cmd=="NAMES":
        row=find_channel(args[0]) if args else None
        if row and row["id"] in c.joined:
            await send(c,reply(c,"353",f"= {args[0]} :{await names(c,row)}")); await send(c,reply(c,"366",f"{args[0]} :End of /NAMES list"))
        else: await send(c,reply(c,"366",f"{args[0] if args else '*'} :End of /NAMES list"))
    elif cmd=="WHO": await send(c,reply(c,"315",f"{args[0] if args else '*'} :End of /WHO list"))
    elif cmd=="LIST":
        await send(c,reply(c,"321","Channel :Users Name"))
        for cid,n in c.joined.items():
            row=get_channel(cid); count=_CONN.execute("SELECT COUNT(*) n FROM channel_members WHERE channel_id=?",(cid,)).fetchone()["n"]
            await send(c,reply(c,"322",f"{n} {count} :{row['topic']}"))
        await send(c,reply(c,"323",":End of /LIST"))
    elif cmd=="TOPIC":
        row=find_channel(args[0])
        if not row or row["id"] not in c.joined: await send(c,reply(c,"403",f"{args[0]} :No such channel"))
        elif row["topic"]: await send(c,reply(c,"332",f"{args[0]} :{row['topic']}"))
        else: await send(c,reply(c,"331",f"{args[0]} :No topic is set"))
    elif cmd=="MODE":
        row=find_channel(args[0])
        if args[0].startswith("#"):
            if row and row["id"] in c.joined:
                await send(c,reply(c,"324",f"{args[0]} +nt"))
            else:
                await send(c,reply(c,"403",f"{args[0]} :No such channel"))
        else:
            await send(c,reply(c,"221","+i"))
async def handle(reader,writer):
    class C:pass
    c=C();c.reader=reader;c.writer=writer;c.uid=None;c.nick=None;c.user=None;c.registered=False;c.joined={};c.closed=False;clients.add(c)
    try:
        while not c.closed:
            line=await reader.readline()
            if not line:break
            cmd,args=parse_line(line.decode(errors="ignore"))
            if cmd: await dispatch(c,cmd,args)
    finally: clients.discard(c); writer.close(); await writer.wait_closed()
async def main():
    asyncio.create_task(tail_loop())
    server=await asyncio.start_server(handle,"0.0.0.0",6667,reuse_address=True)
    async with server: await server.serve_forever()
if __name__=="__main__": asyncio.run(main())

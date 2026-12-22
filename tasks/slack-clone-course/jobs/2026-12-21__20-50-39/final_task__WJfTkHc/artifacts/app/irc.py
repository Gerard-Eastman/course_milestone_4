import asyncio, os, re
from core import db, tx, now, get_channel, role_of, is_ch_member, user_obj, emit, can_access, message_obj, resolve_mentions, head

CONNS=[]
SENDING={}
EVENT_WAKE=asyncio.Event()
NICK_RE=re.compile(r"^[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}$")
KNOWN={"PASS","NICK","USER","PING","PONG","QUIT","JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"}

def parse_line(line):
    line=line.rstrip("\r\n")
    if line.startswith(":"):
        p=line.find(" ")
        if p>=0: line=line[p+1:]
    if not line: return None,[]
    parts=[]; cur=""
    for x in line.split(" "):
        if x=="" and not cur: continue
        if x.startswith(":"):
            parts.append(x[1:]+" "+ " ".join(line.split(" ")[len(parts)+1:]))
            return parts[0].upper(),parts[1:]
        parts.append(x)
    return parts[0].upper(),parts[1:]

def send(c,line):
    c.writer.write((":huddle "+line+"\r\n").encode())

def target(c):
    return c.nick or "*"

def numeric(c,code,rest):
    send(c,f"{code} {rest}")

def find_channel(name):
    if not isinstance(name,str) or not name.startswith("#") or "/" not in name[1:]: return None
    x=name[1:].split("/",1)
    if not x[0] or not x[1]: return None
    c=db()
    r=c.execute("SELECT ch.* FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=? AND ch.is_dm=0",(x[0],x[1])).fetchone()
    c.close()
    return r

def irc_name(ch):
    c=db(); r=c.execute("SELECT slug FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone(); c.close()
    return "#"+r["slug"]+"/"+ch["name"] if r else ""

def registered_nicks(cid):
    out=[]
    for c in list(CONNS):
        if c.registered and cid in c.joined:
            out.append(c.nick)
    return out

def registration(c):
    if c.registered or not c.user or not c.nick: return
    if not c.auth:
        numeric(c,"464",f"{target(c)} :Password incorrect")
        return
    c.registered=True
    numeric(c,"001",f"{c.nick} :Welcome to the Huddle IRC gateway {c.nick}!{c.user}@huddle")
    numeric(c,"002",f"{c.nick} :Your host is huddle")
    numeric(c,"003",f"{c.nick} :This server was created today")
    numeric(c,"004",f"{c.nick} huddle huddle-1.0 o nt")
    numeric(c,"005",f"{c.nick} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server")
    numeric(c,"422",f"{c.nick} :MOTD File is missing")

def auth_token(c,token):
    x=db(); r=x.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(token,)).fetchone(); x.close()
    if not r:
        numeric(c,"464",f"{target(c)} :Password incorrect"); return
    c.auth=True; c.userrow=r; c.uid=r["id"]

def join_one(c,name):
    ch=find_channel(name)
    if not ch:
        numeric(c,"403",f"{c.nick} {name} :No such channel"); return
    x=db()
    if ch["is_archived"] or ch["is_private"] and not is_ch_member(x,ch["id"],c.uid):
        x.close(); numeric(c,"403",f"{c.nick} {name} :No such channel"); return
    role=role_of(x,ch["workspace_id"],c.uid)
    if not is_ch_member(x,ch["id"],c.uid):
        if ch["is_private"] or role=="guest":
            x.close(); numeric(c,"403",f"{c.nick} {name} :No such channel"); return
        ws=x.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
        if not role and ws["join_mode"]!="open":
            x.close(); numeric(c,"403",f"{c.nick} {name} :No such channel"); return
        with tx() as t:
            if not role:
                t.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(ch["workspace_id"],c.uid,"member",now()))
            if not t.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],c.uid)).fetchone():
                t.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(ch["id"],c.uid,now()))
                joined_user=user_obj(t.execute("SELECT * FROM users WHERE id=?",(c.uid,)).fetchone())
                emit(t,ch["id"],"member.joined",{"user_id":c.uid,"user":joined_user})
    x.close()
    c.joined[ch["id"]]=name
    c.writer.write(f":{c.nick}!{c.user}@huddle JOIN {name}\r\n".encode())
    names=" ".join(registered_nicks(ch["id"]))
    numeric(c,"353",f"{c.nick} = {name} :{names}")
    numeric(c,"366",f"{c.nick} {name} :End of /NAMES list")

def names(c,name):
    ch=find_channel(name) if name else None
    if not ch or ch["id"] not in c.joined:
        numeric(c,"366",f"{c.nick} {name or '*'} :End of /NAMES list"); return
    numeric(c,"353",f"{c.nick} = {name} :{' '.join(registered_nicks(ch['id']))}")
    numeric(c,"366",f"{c.nick} {name} :End of /NAMES list")

def irc_post(channel_id, user_id, body):
    with tx() as c:
        ch=c.execute("SELECT * FROM channels WHERE id=?",(channel_id,)).fetchone()
        if not ch or ch["is_archived"] or not can_access(c,channel_id,user_id): return None
        cur=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(channel_id,user_id,body,None,now()))
        mid=cur.lastrowid
        for uid in resolve_mentions(c,body,user_id,ch["workspace_id"],channel_id):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,uid))
        eid,_=emit(c,channel_id,"message.created",{"message":message_obj(c,c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone())})
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
        return mid

async def deliver(row):
    try: frame=__import__("json").loads(row["payload"])
    except Exception: return
    if frame.get("type")!="message.created": return
    mid=frame.get("message",{}).get("id")
    source=SENDING.pop(mid,None)
    if source:
        sender,prefix=source
    else:
        c=db(); u=c.execute("SELECT username FROM users WHERE id=?",(frame["message"]["author_id"],)).fetchone(); prefix=(u["username"] if u else "user")+"!"+(u["username"] if u else "user")+"@huddle"; sender=None; c.close()
    c=db(); ch=c.execute("SELECT * FROM channels WHERE id=?",(row["channel_id"],)).fetchone(); c.close()
    if not ch: return
    name=irc_name(ch); body=frame["message"].get("body","")
    for conn in list(CONNS):
        if conn.registered and row["channel_id"] in conn.joined and conn is not sender:
            for line in body.split("\n"):
                line=line.replace("\r","")
                if line: conn.writer.write(f":{prefix} PRIVMSG {name} :{line}\r\n".encode())
            try: await conn.writer.drain()
            except Exception: pass

async def tail_loop():
    c=db(); pos=c.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]; c.close()
    while True:
        try:
            try: await asyncio.wait_for(EVENT_WAKE.wait(),0.1)
            except asyncio.TimeoutError: pass
            EVENT_WAKE.clear()
            c=db(); rows=c.execute("SELECT seq,channel_id,event_id,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall(); c.close()
            for row in rows:
                pos=row["seq"]
                await deliver(row)
        except asyncio.CancelledError: return
        except Exception: await asyncio.sleep(.1)

def dispatch(c,cmd,args):
    if cmd not in KNOWN:
        numeric(c,"421",f"{target(c)} {cmd} :Unknown command"); return
    if cmd=="PASS":
        if c.registered: numeric(c,"462",f"{c.nick} :You may not reregister")
        elif not args: numeric(c,"461","* PASS :Not enough parameters")
        else: auth_token(c,args[0]); registration(c)
        return
    if cmd=="NICK":
        if c.registered and not args: numeric(c,"431",f"{target(c)} :No nickname given"); return
        if not args: numeric(c,"431",f"{target(c)} :No nickname given"); return
        n=args[0]
        if not NICK_RE.fullmatch(n): numeric(c,"432",f"{target(c)} {n} :Erroneous nickname"); return
        if any(x is not c and x.nick and x.nick.lower()==n.lower() for x in CONNS):
            numeric(c,"433",f"{target(c)} {n} :Nickname is already in use"); return
        old=c.nick; c.nick=n
        if c.registered:
            c.writer.write(f":{old}!{c.user}@huddle NICK :{n}\r\n".encode())
        else: registration(c)
        return
    if cmd=="USER":
        if c.registered: numeric(c,"462",f"{c.nick} :You may not reregister")
        elif not args: numeric(c,"461",f"{target(c)} USER :Not enough parameters")
        else: c.user=args[0]; registration(c)
        return
    if cmd=="PING":
        send(c,"PONG huddle :"+(" ".join(args) if args else "")); return
    if cmd=="PONG": return
    if cmd=="QUIT": c.closed=True; return
    if not c.registered:
        numeric(c,"451",f"{target(c)} :You have not registered"); return
    if cmd in ("JOIN","TOPIC","MODE") and not args:
        numeric(c,"461",f"{c.nick} {cmd} :Not enough parameters"); return
    if cmd=="JOIN":
        for n in args[0].split(","): join_one(c,n)
    elif cmd=="NAMES": names(c,args[0] if args else None)
    elif cmd=="WHO": numeric(c,"315",f"{c.nick} {args[0] if args else '*'} :End of /WHO list")
    elif cmd=="LIST":
        numeric(c,"321",f"{c.nick} Channel :Users Name")
        x=db(); rows=x.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id ORDER BY ch.id").fetchall()
        for r in rows:
            if r["id"] in c.joined:
                n=x.execute("SELECT COUNT(*) n FROM channel_members WHERE channel_id=?",(r["id"],)).fetchone()["n"]
                numeric(c,"322",f"{c.nick} #{r['slug']}/{r['name']} {n} :{r['topic']}")
        x.close(); numeric(c,"323",f"{c.nick} :End of /LIST")
    elif cmd in ("TOPIC","MODE"):
        name=args[0]
        if cmd=="MODE" and not name.startswith("#"):
            numeric(c,"221",f"{c.nick} +i")
            return
        ch=find_channel(name)
        if not ch or ch["id"] not in c.joined: numeric(c,"403",f"{c.nick} {name} :No such channel")
        elif cmd=="TOPIC":
            if ch["topic"]: numeric(c,"332",f"{c.nick} {name} :{ch['topic']}")
            else: numeric(c,"331",f"{c.nick} {name} :No topic is set")
        else:
            numeric(c,"324",f"{c.nick} {name} +nt") if name.startswith("#") else numeric(c,"221",f"{c.nick} +i")
    elif cmd=="PRIVMSG":
        if len(args)<2:
            numeric(c,"461",f"{c.nick} PRIVMSG :Not enough parameters"); return
        name,text=args[0],args[1]
        if not name.startswith("#"):
            numeric(c,"401",f"{c.nick} {name} :No such nick/channel"); return
        ch=find_channel(name)
        if not ch or ch["id"] not in c.joined:
            numeric(c,"404",f"{c.nick} {name} :Cannot send to channel"); return
        if not text.strip():
            numeric(c,"412",f"{c.nick} :No text to send"); return
        mid=irc_post(ch["id"],c.uid,text)
        if mid is None:
            numeric(c,"404",f"{c.nick} {name} :Cannot send to channel"); return
        SENDING[mid]=(c,f"{c.nick}!{c.user}@huddle")
        EVENT_WAKE.set()

async def handle_client(reader,writer):
    c=type("IRC",(),{})(); c.reader=reader; c.writer=writer; c.nick=None; c.user=None; c.uid=None; c.auth=False; c.registered=False; c.joined={}; c.closed=False
    CONNS.append(c)
    try:
        while not reader.at_eof() and not c.closed:
            raw=await reader.readline()
            if not raw: break
            parsed=parse_line(raw.decode(errors="replace"))
            if parsed: dispatch(c,*parsed); await writer.drain()
    finally:
        if c in CONNS: CONNS.remove(c)
        writer.close(); await writer.wait_closed()

async def main():
    s=await asyncio.start_server(handle_client,"0.0.0.0",6667,reuse_address=True)
    task=asyncio.create_task(tail_loop())
    async with s: await s.serve_forever()

asyncio.run(main())

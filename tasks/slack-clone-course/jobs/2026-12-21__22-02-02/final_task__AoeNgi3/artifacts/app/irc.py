import asyncio, os, signal, json
from core import db, tx, now, user_obj, role_of, is_ch_member, get_channel, emit, head, can_access, message_obj, resolve_mentions
CONNS=[]
IRC_SENT={}
IRC_WAKE=None
PARENT=os.getppid()
def parse_line(line):
    line=line.rstrip("\r\n")
    if not line: return "",[]
    if line.startswith(":") and " " in line: line=line.split(" ",1)[1]
    if " :" in line:
        a,b=line.split(" :",1); return (a.split()[0].upper(),a.split()[1:]+[b]) if a.split() else ("",[])
    p=line.split(); return (p[0].upper(),p[1:]) if p else ("",[])
def prefix(s): return f":{s['nick']}!{s['user_name']}@huddle"
def target(s): return s["nick"] or "*"
async def send(s,line):
    try: s["w"].write((line+"\r\n").encode()); await s["w"].drain()
    except Exception: pass
async def numeric(s,code,rest):
    await send(s,f":huddle {code} {rest}")
def find_channel(name):
    if not isinstance(name,str) or not name.startswith("#") or "/" not in name[1:]: return None
    slug,n=name[1:].split("/",1)
    return db().execute("SELECT c.*,w.slug,w.join_mode,w.owner_id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0",(slug,n)).fetchone()
def nicks(cid):
    return " ".join(x["nick"] for x in CONNS if cid in x["joined"] and x["nick"])
async def names(s,c,name):
    await numeric(s,"353",f"{s['nick']} = {name} :{nicks(c['id'])}")
    await numeric(s,"366",f"{s['nick']} {name} :End of /NAMES list")
async def join_one(s,name):
    c=find_channel(name)
    if not c: return await numeric(s,"403",f"{s['nick']} {name} :No such channel")
    uid=s["user"]["id"]; role=role_of(uid,c["workspace_id"])
    if c["is_archived"] or c["is_private"] and not is_ch_member(uid,c["id"]) or role=="guest" or (not role and c["join_mode"]!="open"):
        return await numeric(s,"403",f"{s['nick']} {name} :No such channel")
    added=False
    with tx() as x:
        if not role:
            x.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(c["workspace_id"],uid,"member",now()))
        if not is_ch_member(uid,c["id"]):
            x.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(c["id"],uid,now()))
            emit(x,c["id"],"member.joined",{"user_id":uid,"user":user_obj(s["user"])})
            added=True
    s["joined"][c["id"]]=name
    await send(s,f"{prefix(s)} JOIN {name}")
    await names(s,c,name)
async def try_register(s):
    if not s["registered"] and s["user"] and s["nick"] and s["user_name"]:
        s["registered"]=True
        for code,text in (("001",f":Welcome to the Huddle IRC gateway {s['nick']}!{s['user_name']}@huddle"),("002",":Your host is huddle"),("003",":This server was created today"),("004","huddle huddle-1.0 o nt"),("005","CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server"),("422",":MOTD File is missing")):
            await numeric(s,code,f"{s['nick']} {text}")
async def dispatch(s,cmd,p):
    known={"PASS","NICK","USER","PING","PONG","QUIT","JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"}
    if cmd not in known: return await numeric(s,"421",f"{target(s)} {cmd} :Unknown command")
    if cmd=="QUIT": s["quit"]=True; return
    if cmd=="PING": return await send(s,f":huddle PONG huddle :{p[-1] if p else ''}")
    if cmd=="PONG": return
    if cmd=="PASS":
        if s["registered"]: return await numeric(s,"462",f"{s['nick']} :You may not reregister")
        if not p: return await numeric(s,"461","* PASS :Not enough parameters")
        r=db().execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(p[0],)).fetchone()
        if not r: return await numeric(s,"464","* :Password incorrect")
        s["user"]=r; return await try_register(s)
    if cmd=="NICK":
        if not p: return await numeric(s,"431",f"{target(s)} :No nickname given")
        n=p[0]
        if len(n)>30 or not all(ch.isalnum() or ch in "_-[]\\^{}|`" for ch in n): return await numeric(s,"432",f"{target(s)} {n} :Erroneous nickname")
        if any(x is not s and x["nick"].lower()==n.lower() for x in CONNS): return await numeric(s,"433",f"{target(s)} {n} :Nickname is already in use")
        old=s["nick"]; s["nick"]=n
        if s["registered"] and old: return await send(s,f":{old}!{s['user_name']}@huddle NICK :{n}")
        if s["user_name"] and not s["user"]: return await numeric(s,"464",f"{n} :Password incorrect")
        return await try_register(s)
    if cmd=="USER":
        if s["registered"]: return await numeric(s,"462",f"{s['nick']} :You may not reregister")
        if not p: return await numeric(s,"461",f"{target(s)} USER :Not enough parameters")
        s["user_name"]=p[0]
        if not s["user"]: return await numeric(s,"464",f"{target(s)} :Password incorrect")
        return await try_register(s)
    if not s["registered"]:
        if cmd in ("JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"): return await numeric(s,"451",f"{target(s)} :You have not registered")
    if cmd=="JOIN":
        if not p: return await numeric(s,"461",f"{s['nick']} JOIN :Not enough parameters")
        for n in p[0].split(","): await join_one(s,n)
    elif cmd=="NAMES":
        if not p: return await numeric(s,"366",f"{s['nick']} * :End of /NAMES list")
        c=find_channel(p[0])
        if c and c["id"] in s["joined"]: await names(s,c,p[0])
        else: await numeric(s,"366",f"{s['nick']} {p[0]} :End of /NAMES list")
    elif cmd=="WHO":
        await numeric(s,"315",f"{s['nick']} {p[0] if p else '*'} :End of /WHO list")
    elif cmd=="LIST":
        await numeric(s,"321",f"{s['nick']} Channel :Users Name")
        for c in db().execute("SELECT c.*,w.slug FROM channels c JOIN channel_members m ON m.channel_id=c.id JOIN workspaces w ON w.id=c.workspace_id WHERE m.user_id=? AND c.is_dm=0 ORDER BY c.id",(s["user"]["id"],)):
            count=db().execute("SELECT COUNT(*) n FROM channel_members WHERE channel_id=?",(c["id"],)).fetchone()["n"]
            await numeric(s,"322",f"{s['nick']} #{c['slug']}/{c['name']} {count} :{c['topic']}")
        await numeric(s,"323",f"{s['nick']} :End of /LIST")
    elif cmd=="TOPIC":
        if not p: return await numeric(s,"461",f"{s['nick']} TOPIC :Not enough parameters")
        c=find_channel(p[0])
        if not c or c["id"] not in s["joined"]: return await numeric(s,"403",f"{s['nick']} {p[0]} :No such channel")
        await numeric(s,"332" if c["topic"] else "331",f"{s['nick']} {p[0]} :{c['topic']}" if c["topic"] else f"{s['nick']} {p[0]} :No topic is set")
    elif cmd=="MODE":
        if not p: return await numeric(s,"461",f"{s['nick']} MODE :Not enough parameters")
        c=find_channel(p[0])
        if c:
            if c["id"] not in s["joined"]: return await numeric(s,"403",f"{s['nick']} {p[0]} :No such channel")
            await numeric(s,"324",f"{s['nick']} {p[0]} +nt")
        elif p[0].startswith("#"):
            await numeric(s,"403",f"{s['nick']} {p[0]} :No such channel")
        else:
            await numeric(s,"221",f"{s['nick']} +i")
    elif cmd=="PRIVMSG":
        if len(p)<2: return await numeric(s,"461",f"{s['nick']} PRIVMSG :Not enough parameters")
        name,text=p[0],p[1]
        if not name.startswith("#"): return await numeric(s,"401",f"{s['nick']} {name} :No such nick/channel")
        c=find_channel(name)
        if not c or c["id"] not in s["joined"] or c["is_archived"] or not can_access(s["user"]["id"],c["id"]):
            return await numeric(s,"404",f"{s['nick']} {name} :Cannot send to channel")
        if not text.strip(): return await numeric(s,"412",f"{s['nick']} :No text to send")
        mid=irc_post(c["id"],s["user"]["id"],text)
        if mid is not None:
            IRC_SENT[mid]=(s,f"{s['nick']}!{s['user_name']}@huddle")
            if IRC_WAKE is not None: IRC_WAKE.set()

def irc_post(channel_id,user_id,body):
    c=get_channel(channel_id)
    if c["is_archived"] or not can_access(user_id,channel_id): return None
    with tx() as x:
        c=get_channel(channel_id)
        if c["is_archived"] or not can_access(user_id,channel_id): return None
        x.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(channel_id,user_id,body,None,now()))
        mid=x.execute("SELECT last_insert_rowid()").fetchone()[0]
        for mention_id in resolve_mentions(body,user_id,c["workspace_id"],channel_id):
            x.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_id))
        r=db().execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        emit(x,channel_id,"message.created",{"message":message_obj(r)})
    return mid
async def deliver(row):
    try: frame=json.loads(row["payload"])
    except Exception: return
    if frame.get("type")!="message.created": return
    msg=frame.get("message") or {}; mid=msg.get("id")
    sent=IRC_SENT.pop(mid,None)
    if sent: sender,prefix_value=sent
    else:
        sender=None
        author=msg.get("author") or {}
        prefix_value=f"{author.get('username','')}!{author.get('username','')}@huddle"
    c=db().execute("SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?",(row["channel_id"],)).fetchone()
    if not c: return
    name=f"#{c['slug']}/{c['name']}"
    body=msg.get("body","")
    for conn in list(CONNS):
        if conn is sender or row["channel_id"] not in conn["joined"]: continue
        for line in body.replace("\r","").split("\n"):
            if line: await send(conn,f":{prefix_value} PRIVMSG {name} :{line}")
async def irc_tail():
    pos=db().execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]
    while True:
        try:
            if IRC_WAKE is not None:
                try: await asyncio.wait_for(IRC_WAKE.wait(),.1)
                except asyncio.TimeoutError: pass
                IRC_WAKE.clear()
            rows=db().execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 1000",(pos,)).fetchall()
            for row in rows:
                pos=row["seq"]
                if row["channel_id"]!=0: await deliver(row)
        except Exception:
            await asyncio.sleep(.1)
async def handle_client(r,w):
    s={"r":r,"w":w,"user":None,"nick":"","user_name":"","registered":False,"joined":{},"quit":False}; CONNS.append(s)
    try:
        while not s["quit"]:
            line=await r.readline()
            if not line: break
            cmd,p=parse_line(line.decode(errors="replace"))
            if cmd: await dispatch(s,cmd,p)
    finally:
        if s in CONNS:
            CONNS.remove(s); w.close(); await w.wait_closed()
async def main():
    global IRC_WAKE
    IRC_WAKE=asyncio.Event()
    asyncio.create_task(irc_tail())
    srv=await asyncio.start_server(handle_client,"0.0.0.0",6667,reuse_address=True)
    async with srv: await srv.serve_forever()
if __name__=="__main__": asyncio.run(main())

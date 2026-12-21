import asyncio, os, re, json, core
CLIENTS=[]
NICKS={}
IRC_SENDERS={}
def parse_line(line):
    line=line.rstrip("\r\n")
    if line.startswith(":"): line=line.split(" ",1)[1] if " " in line else ""
    if not line: return "",[]
    parts=line.split(" "); out=[]; i=0
    while i<len(parts):
        if parts[i].startswith(":"):
            out.append(" ".join(parts[i:])[1:]); break
        if parts[i]!="": out.append(parts[i])
        i+=1
    return (out[0].upper(),out[1:])
async def send(w,text): w.write((text+"\r\n").encode()); await w.drain()
def numeric(c,code,text,target=None):
    t=target or c.get("nick") or "*"
    return f":huddle {code} {t} {text}"
async def register(c):
    if c["registered"] or not c["nick"] or not c["username"]: return
    if not c["user"]:
        await send(c["writer"],numeric(c,464,":Password incorrect"))
        return
    c["registered"]=True; n=c["nick"]; u=c["username"]
    for x in [
        f"001 {n} :Welcome to the Huddle IRC gateway {n}!{u}@huddle",
        f"002 {n} :Your host is huddle",
        f"003 {n} :This server was created today",
        f"004 {n} huddle huddle-1.0 o nt",
        f"005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server",
        f"422 {n} :MOTD File is missing"]: await send(c["writer"],":huddle "+x)
async def irc_join(c,r,name):
    db=core.db(); cm=db.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(r["id"],c["user"]["id"])).fetchone()
    if not cm and (r["is_private"] or r["is_dm"] or r["is_archived"]):
        db.close(); await send(c["writer"],numeric(c,403,name+" :No such channel")); return
    if not cm:
        w=db.execute("SELECT * FROM workspaces WHERE id=?",(r["workspace_id"],)).fetchone()
        if not w or w["join_mode"]!="open":
            db.close(); await send(c["writer"],numeric(c,403,name+" :No such channel")); return
        with core.tx(db):
            if not db.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(r["workspace_id"],c["user"]["id"])).fetchone():
                db.execute("INSERT INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(r["workspace_id"],c["user"]["id"],"member",core.now()))
            db.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(r["id"],c["user"]["id"],core.now()))
            u=db.execute("SELECT * FROM users WHERE id=?",(c["user"]["id"],)).fetchone()
            core.emit(db,r["id"],"member.joined",{"user_id":int(c["user"]["id"]),"user":core.user_obj(u)})
        cm=True
    db.close(); c.setdefault("channels",set()).add(int(r["id"]))
    await send(c["writer"],f":{c['nick']}!{c['username']}@huddle JOIN {name}")
    names=[x["nick"] for x in CLIENTS if x.get("registered") and int(r["id"]) in x.get("channels",set())]
    await send(c["writer"],numeric(c,353,f"= {name} :{' '.join(names)}"))
    await send(c["writer"],numeric(c,366,f"{name} :End of /NAMES list"))

async def irc_post(cid, uid, body):
    c=core.db(); q=c.execute("SELECT * FROM channels WHERE id=?",(cid,)).fetchone()
    if not q or q["is_archived"] or not core.can_access(c,q,uid): c.close(); return None
    with core.tx(c):
        t=core.now()
        c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,deleted) VALUES(?,?,?,?,?,0)",(cid,uid,body,None,t))
        mid=int(c.execute("SELECT last_insert_rowid()").fetchone()[0])
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        w=c.execute("SELECT workspace_id FROM channels WHERE id=?",(cid,)).fetchone()
        for mention_id in core.resolve_mentions(c,body,uid,w["workspace_id"],cid):
            c.execute("INSERT INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mention_id))
        r=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        eid,frame=core.emit(c,cid,"message.created",{"message":core.message_obj(c,r)})
        c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
    c.close(); return mid

async def irc_tail():
    c=core.db(); pos=int(c.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()["n"]); c.close()
    while True:
        try:
            c=core.db(); rows=c.execute("SELECT seq,payload FROM events WHERE seq>? ORDER BY seq",(pos,)).fetchall(); c.close()
            for row in rows:
                pos=int(row["seq"]); f=json.loads(row["payload"])
                if f.get("type")!="message.created": continue
                m=f.get("message",{}); cid=int(f["channel_id"]); mid=int(m.get("id",0))
                c=core.db(); q=c.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ch.id=?",(cid,)).fetchone(); a=c.execute("SELECT username FROM users WHERE id=?",(m.get("author_id"),)).fetchone(); c.close()
                if not q: continue
                sender=IRC_SENDERS.pop(mid,None)
                if sender and sender[0] not in CLIENTS: sender=None
                prefix=sender[1] if sender else (a["username"]+"!"+a["username"]+"@huddle" if a else "huddle!huddle@huddle")
                name=f"#{q['slug']}/{q['name']}"
                for x in list(CLIENTS):
                    if x.get("registered") and cid in x.get("channels",set()) and x is not (sender[0] if sender else None):
                        for line in str(m.get("body","")).split("\n"):
                            if line.strip(): await send(x["writer"],f":{prefix} PRIVMSG {name} :{line.rstrip(chr(13))}")
            await asyncio.sleep(.1)
        except asyncio.CancelledError: return
        except Exception: await asyncio.sleep(.1)

async def handle(reader,writer):
    c={"reader":reader,"writer":writer,"user":None,"nick":None,"username":None,"registered":False}
    CLIENTS.append(c)
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            cmd,args=parse_line(raw.decode(errors="replace"))
            if not cmd: continue
            target=c["nick"] or "*"
            if cmd=="PASS":
                if c["registered"]: await send(writer,numeric(c,462,":You may not reregister")); continue
                if not args: await send(writer,numeric(c,461,"PASS :Not enough parameters")); continue
                db=core.db(); r=db.execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(args[0],)).fetchone(); db.close()
                if not r: await send(writer,numeric(c,464,":Password incorrect"))
                else: c["user"]=r
                await register(c)
            elif cmd=="NICK":
                if not args: await send(writer,numeric(c,431,":No nickname given")); continue
                n=args[0]
                allowed_nick=set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-[]\\^{}|`")
                if not (1<=len(n)<=30 and all(ch in allowed_nick for ch in n)): await send(writer,numeric(c,432,n+" :Erroneous nickname")); continue
                old=NICKS.get(n.lower())
                if old is not None and old is not c: await send(writer,numeric(c,433,n+" :Nickname is already in use")); continue
                if c["nick"] and c["nick"].lower()!=n.lower():
                    NICKS.pop(c["nick"].lower(),None)
                    await send(writer,f":{c['nick']}!{c['username']}@huddle NICK :{n}")
                c["nick"]=n; NICKS[n.lower()]=c; await register(c)
            elif cmd=="USER":
                if c["registered"]: await send(writer,numeric(c,462,":You may not reregister")); continue
                if not args: await send(writer,numeric(c,461,"USER :Not enough parameters")); continue
                c["username"]=args[0]; await register(c)
            elif cmd=="PING":
                await send(writer,":huddle PONG huddle :"+(args[0] if args else ""))
            elif cmd=="PONG": pass
            elif cmd=="QUIT": break
            elif cmd in ("JOIN","NAMES","WHO","LIST","TOPIC","MODE","PRIVMSG") and not c["registered"]:
                await send(writer,numeric(c,451,":You have not registered"))
            elif cmd=="PRIVMSG":
                if len(args)<2: await send(writer,numeric(c,461,"PRIVMSG :Not enough parameters")); continue
                target,text=args[0],args[1]
                if not text.strip(): await send(writer,numeric(c,412,":No text to send")); continue
                if not target.startswith("#"): await send(writer,numeric(c,401,target+" :No such nick/channel")); continue
                db=core.db(); r=db.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ('#'||w.slug||'/'||ch.name)=?",(target,)).fetchone(); db.close()
                if not r or int(r["id"]) not in c.get("channels",set()): await send(writer,numeric(c,404,target+" :Cannot send to channel")); continue
                mid=await irc_post(int(r["id"]),int(c["user"]["id"]),text)
                if mid is None: await send(writer,numeric(c,404,target+" :Cannot send to channel"))
                else: IRC_SENDERS[mid]=(c,f"{c['nick']}!{c['username']}@huddle")
            elif cmd=="NAMES":
                name=args[0] if args else "*"
                db=core.db(); r=db.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ('#'||w.slug||'/'||ch.name)=?",(name,)).fetchone()
                if r and int(r["id"]) in c.get("channels",set()):
                    names=[x["nick"] for x in CLIENTS if x.get("registered") and int(r["id"]) in x.get("channels",set())]
                    db.close(); await send(writer,numeric(c,353,f"= {name} :{' '.join(names)}")); await send(writer,numeric(c,366,f"{name} :End of /NAMES list"))
                else:
                    db.close(); await send(writer,numeric(c,366,f"{name} :End of /NAMES list"))
            elif cmd=="JOIN":
                if not args: await send(writer,numeric(c,461,"JOIN :Not enough parameters")); continue
                for name in args[0].split(","):
                    db=core.db(); r=db.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ('#'||w.slug||'/'||ch.name)=?",(name,)).fetchone(); db.close()
                    if not r: await send(writer,numeric(c,403,name+" :No such channel")); continue
                    await irc_join(c,r,name)
            elif cmd=="LIST":
                await send(writer,numeric(c,321,"Channel :Users Name"))
                db=core.db()
                rows=db.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id JOIN channel_members cm ON cm.channel_id=ch.id WHERE cm.user_id=? ORDER BY ch.id",(c["user"]["id"],)).fetchall()
                for r in rows:
                    count=db.execute("SELECT COUNT(*) n FROM channel_members WHERE channel_id=?",(r["id"],)).fetchone()["n"]
                    await send(writer,numeric(c,322,f"#{r['slug']}/{r['name']} {count} :{r['topic'] or ''}"))
                db.close(); await send(writer,numeric(c,323,":End of /LIST"))
            elif cmd=="TOPIC":
                if not args:
                    await send(writer,numeric(c,461,"TOPIC :Not enough parameters"))
                    continue
                name=args[0]
                db=core.db(); r=db.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ('#'||w.slug||'/'||ch.name)=?",(name,)).fetchone()
                if not r or int(r["id"]) not in c.get("channels",set()):
                    db.close(); await send(writer,numeric(c,403,name+" :No such channel"))
                elif r["topic"]:
                    topic=r["topic"]; db.close(); await send(writer,numeric(c,332,f"{name} :{topic}"))
                else:
                    db.close(); await send(writer,numeric(c,331,f"{name} :No topic is set"))
            elif cmd=="MODE":
                if not args:
                    await send(writer,numeric(c,461,"MODE :Not enough parameters"))
                    continue
                name=args[0]
                if not name.startswith("#"):
                    await send(writer,numeric(c,221,"+i"))
                else:
                    db=core.db(); r=db.execute("SELECT ch.* FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ('#'||w.slug||'/'||ch.name)=?",(name,)).fetchone(); db.close()
                    if not r or int(r["id"]) not in c.get("channels",set()):
                        await send(writer,numeric(c,403,name+" :No such channel"))
                    else:
                        await send(writer,numeric(c,324,f"{name} +nt"))
            elif cmd=="WHO":
                await send(writer,numeric(c,315,(args[0] if args else "*")+" :End of /WHO list"))
            else: await send(writer,numeric(c,421,cmd+" :Unknown command"))
    finally:
        if c["nick"]:
            NICKS.pop(c["nick"].lower(),None)
        if c in CLIENTS:
            CLIENTS.remove(c)
        writer.close()
        await writer.wait_closed()

async def main():
    server=await asyncio.start_server(handle,"0.0.0.0",6667,reuse_address=True)
    task=asyncio.create_task(irc_tail())
    async with server:
        await server.serve_forever()
    task.cancel()
if __name__=="__main__": asyncio.run(main())

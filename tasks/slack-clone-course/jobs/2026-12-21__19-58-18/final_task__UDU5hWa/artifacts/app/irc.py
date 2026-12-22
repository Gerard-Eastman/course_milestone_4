import asyncio, os, re, json
from core import CONN, tx, now, auth_token, emit, message_obj, resolve_mentions
OPEN=[]
SENT={}
VALID=set("PASS NICK USER PING PONG QUIT JOIN PRIVMSG NAMES WHO LIST TOPIC MODE".split())
def parse_line(line):
    line=line.rstrip("\r\n")
    if not line: return "",[]
    if line.startswith(":") and " " in line: line=line.split(" ",1)[1]
    bits=line.split(" "); cmd=bits.pop(0).upper(); args=[]; i=0
    while i<len(bits):
        if bits[i].startswith(":"): args.append(" ".join(bits[i:])[1:]); break
        if bits[i]!="": args.append(bits[i])
        i+=1
    return cmd,args
async def handle(reader,writer):
    state={"user":None,"nick":None,"username":None,"registered":False,"joined":{}}
    async def send(code,rest="",prefix=True):
        t=state["nick"] or "*"
        if code=="RAW": line=rest
        elif code=="PONG": line=":huddle PONG huddle :"+rest
        else: line=":huddle "+str(code)+" "+t+(" "+rest.lstrip() if rest else "")
        writer.write((line+"\r\n").encode()); await writer.drain()
    async def register():
        if not state["registered"] and state["user"] and state["nick"] and state["username"]:
            state["registered"]=True; n=state["nick"]; u=state["username"]
            OPEN.append((state,writer))
            await send("001",n+" :Welcome to the Huddle IRC gateway "+n+"!"+u+"@huddle")
            await send("002"," :Your host is huddle"); await send("003"," :This server was created today")
            await send("004"," huddle huddle-1.0 o nt")
            await send("005"," CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server")
            await send("422"," :MOTD File is missing")
    def find(name):
        if not name.startswith("#") or "/" not in name: return None
        slug,ch=name[1:].split("/",1)
        return CONN.execute("SELECT c.*,w.slug,w.owner_id,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?",(slug,ch)).fetchone()
    async def names(c,name):
        vals=[]
        for x in OPEN:
            if x[0]["nick"] and c["id"] in x[0]["joined"]: vals.append(x[0]["nick"])
        await send("353"," = "+name+" :"+ " ".join(vals)); await send("366"," "+name+" :End of /NAMES list")
    async def join(name):
        c=find(name)
        if not c: await send("403"," "+name+" :No such channel"); return
        uid=state["user"]["id"]; cm=CONN.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(c["id"],uid)).fetchone()
        allowed=bool(cm)
        if not allowed and not c["is_private"] and not c["is_dm"] and not c["is_archived"]:
            role=CONN.execute("SELECT role FROM members WHERE workspace_id=? AND user_id=?",(c["workspace_id"],uid)).fetchone()
            if role and role["role"] in ("owner","admin","member") and c["join_mode"]=="open": allowed=True
            elif role and role["role"] in ("owner","admin","member"): allowed=True
            elif not role and c["join_mode"]=="open":
                with tx() as d:
                    d.execute("INSERT OR IGNORE INTO members VALUES(?,?,?,?)",(c["workspace_id"],uid,"member",now()))
                    allowed=True
        if not allowed: await send("403"," "+name+" :No such channel"); return
        if not cm:
            with tx() as d:
                d.execute("INSERT OR IGNORE INTO channel_members VALUES(?,?,?)",(c["id"],uid,now()))
                emit(d,c["id"],"member.joined",{"user_id":uid,"user":{"id":uid,"username":state["user"]["username"],"display_name":state["user"]["display_name"],"timezone":state["user"]["timezone"],"avatar_url":state["user"]["avatar_url"],"status_text":state["user"]["status_text"],"status_emoji":state["user"]["status_emoji"]}})
        state["joined"][c["id"]]=name
        await send("RAW",":"+state["nick"]+"!"+state["username"]+"@huddle JOIN "+name); await names(c,name)
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            cmd,args=parse_line(raw.decode(errors="ignore"))
            if not cmd: continue
            if cmd not in VALID: await send("421"," "+cmd+" :Unknown command"); continue
            if cmd=="PASS":
                if state["registered"]: await send("462"," :You may not reregister"); continue
                if not args: await send("461"," PASS :Not enough parameters"); continue
                u=auth_token(args[0])
                if not u: await send("464"," :Password incorrect")
                else: state["user"]=u
                await register(); continue
            if cmd=="NICK":
                if state["registered"]:
                    if not args: await send("431"," :No nickname given"); continue
                    nn=args[0]
                    if not re.fullmatch(r"[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}",nn): await send("432"," "+nn+" :Erroneous nickname"); continue
                    if any(x[0]["nick"] and x[0]["nick"].lower()==nn.lower() and x[0] is not state for x in OPEN): await send("433"," "+nn+" :Nickname is already in use"); continue
                    old=state["nick"]; state["nick"]=nn; await send("RAW",":"+old+"!"+state["username"]+"@huddle NICK :"+nn); continue
                if not args: await send("431"," :No nickname given"); continue
                nn=args[0]
                if not re.fullmatch(r"[A-Za-z0-9_\-\[\]\\\^{}|`]{1,30}",nn): await send("432"," "+nn+" :Erroneous nickname"); continue
                if any(x[0]["nick"] and x[0]["nick"].lower()==nn.lower() for x in OPEN): await send("433"," "+nn+" :Nickname is already in use"); continue
                state["nick"]=nn
                if state["user"] is None and state["username"]: await send("464"," :Password incorrect")
                await register(); continue
            if cmd=="USER":
                if state["registered"]: await send("462"," :You may not reregister"); continue
                if not args: await send("461"," USER :Not enough parameters"); continue
                state["username"]=args[0]
                if state["user"] is None and state["nick"]: await send("464"," :Password incorrect")
                await register(); continue
            if cmd=="PING": await send("PONG",args[0] if args else ""); continue
            if cmd=="PONG": continue
            if cmd=="QUIT": break
            if not state["registered"]:
                if cmd in ("JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"): await send("451"," :You have not registered")
                continue
            if cmd=="JOIN":
                if not args: await send("461"," JOIN :Not enough parameters"); continue
                for name in args[0].split(","): await join(name)
            elif cmd=="PRIVMSG":
                if len(args)<2: await send("461"," PRIVMSG :Not enough parameters"); continue
                target,body=args[0],args[1]
                if not body.strip():
                    await send("412"," :No text to send"); continue
                c=find(target) if target.startswith("#") else None
                if not c:
                    await send("401" if not target.startswith("#") else "404"," "+target+" :"+("No such nick/channel" if not target.startswith("#") else "Cannot send to channel")); continue
                if c["id"] not in state["joined"] or c["is_archived"]:
                    await send("404"," "+target+" :Cannot send to channel"); continue
                with tx() as d:
                    d.execute("INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)",(c["id"],state["user"]["id"],body,now()))
                    mid=d.execute("SELECT last_insert_rowid()").fetchone()[0]
                    wid=c["workspace_id"]
                    for muid in resolve_mentions(body,state["user"]["id"],wid,c["id"]):
                        d.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(mid,muid))
                    mr=d.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
                    eid,_=emit(d,c["id"],"message.created",{"message":message_obj(mr)})
                    d.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,mid))
                SENT[mid]=(writer,state["nick"]+"!"+state["username"]+"@huddle")
            elif cmd=="NAMES":
                if not args: await send("366"," * :End of /NAMES list"); continue
                c=find(args[0])
                if c and c["id"] in state["joined"]: await names(c,args[0])
                else: await send("366"," "+args[0]+" :End of /NAMES list")
            elif cmd=="WHO": await send("315"," "+(args[0] if args else "*")+" :End of /WHO list")
            elif cmd=="LIST":
                await send("321"," Channel :Users Name")
                for c in CONN.execute("SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id ORDER BY c.id"):
                    if c["id"] in state["joined"]:
                        n=CONN.execute("SELECT count(*) n FROM channel_members WHERE channel_id=?",(c["id"],)).fetchone()["n"]
                        await send("322"," #"+c["slug"]+"/"+c["name"]+" "+str(n)+" :"+c["topic"])
                await send("323"," :End of /LIST")
            elif cmd=="TOPIC":
                if not args: await send("461"," TOPIC :Not enough parameters"); continue
                c=find(args[0])
                if not c or c["id"] not in state["joined"]: await send("403"," "+args[0]+" :No such channel")
                elif c["topic"]: await send("332"," "+args[0]+" :"+c["topic"])
                else: await send("331"," "+args[0]+" :No topic is set")
            elif cmd=="MODE":
                if not args: await send("461"," MODE :Not enough parameters"); continue
                if args[0].startswith("#"):
                    c=find(args[0])
                    if not c or c["id"] not in state["joined"]: await send("403"," "+args[0]+" :No such channel")
                    else: await send("324"," "+args[0]+" +nt")
                else: await send("221"," +i")
    finally:
        for x in list(OPEN):
            if x[0] is state: OPEN.remove(x)
        writer.close()
        try: await writer.wait_closed()
        except: pass
async def event_loop():
    row=CONN.execute("SELECT COALESCE(MAX(seq),0) n FROM events").fetchone()
    seq=row["n"]
    while True:
        try:
            rows=CONN.execute("SELECT seq,payload FROM events WHERE seq>? ORDER BY seq",(seq,)).fetchall()
            for row in rows:
                seq=row["seq"]
                frame=json.loads(row["payload"])
                if frame.get("type") != "message.created": continue
                mid=frame.get("message",{}).get("id")
                mr=CONN.execute("SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?",(mid,)).fetchone()
                if not mr: continue
                target=CONN.execute("SELECT w.slug,c.name FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?",(frame["channel_id"],)).fetchone()
                if not target: continue
                name="#"+target["slug"]+"/"+target["name"]
                author=frame.get("message",{}).get("author",{}) or {}
                sender=SENT.pop(mid,None)
                source=sender[1] if sender else (author.get("username") or mr["username"])+"!"+(author.get("username") or mr["username"])+"@huddle"
                source_writer=sender[0] if sender else None
                body=frame.get("message",{}).get("body",mr["body"])
                for text in body.replace("\r","").split("\n"):
                    if not text: continue
                    line=":"+source+" PRIVMSG "+name+" :"+text+"\r\n"
                    for st,w in list(OPEN):
                        if w is source_writer: continue
                        if frame["channel_id"] in st["joined"] and st["user"] and w:
                            try:
                                w.write(line.encode()); await w.drain()
                            except Exception: pass
        except Exception: pass
        await asyncio.sleep(0.05)

async def main():
    server=await asyncio.start_server(handle,"0.0.0.0",6667,reuse_address=True)
    asyncio.create_task(event_loop())
    async with server: await server.serve_forever()
asyncio.run(main())

import asyncio, sys
sys.path.insert(0,"/app")
import core

clients=[]

async def send(w,line):
    w.write((line+"\r\n").encode()); await w.drain()

async def register_if_ready(w,st):
    if st["registered"] or not (st["valid"] and st["nick"] and st["user"]): return
    n=st["nick"]; st["registered"]=True
    for num,text in [("001","Welcome to Huddle"),("002","Your host is huddle"),("003","This server was created today"),("004","huddle huddle 1 1"),("005","CHANTYPES=#")]:
        await send(w,f":huddle {num} {n} :{text}")
    await send(w,f":huddle 422 {n} :MOTD File is missing")

async def client(reader,writer):
    st={"token":None,"valid":False,"nick":None,"user":None,"registered":False,"joined":set(),"seen":{}}
    async def bridge():
        while not writer.is_closing():
            await asyncio.sleep(.08)
            for cid in list(st["joined"]):
                last=st["seen"].get(cid,0)
                rows=core.db().execute("SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,last)).fetchall()
                for rr in rows:
                    st["seen"][cid]=rr["event_id"]
                    data=__import__("json").loads(rr["payload"])
                    if data.get("type")!="message.created": continue
                    m=data.get("message") or {}
                    u=m.get("author") or {}
                    chan=core.db().execute("SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?",(cid,)).fetchone()
                    if chan and u:
                        await send(writer,f":{u.get('username','user')}!{u.get('username','user')}@huddle PRIVMSG #{chan['slug']}/{chan['name']} :{m.get('body','')}")
    bridge_task=asyncio.create_task(bridge())
    clients.append((writer,st))
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            line=raw.decode(errors="replace").rstrip("\r\n")
            if not line: continue
            if line.startswith(":"):
                line=line.split(" ",1)[1] if " " in line else ""
            parts=line.split(" ",2); cmd=parts[0].upper() if parts else ""
            a=parts[1] if len(parts)>1 else ""
            rest=parts[2] if len(parts)>2 else ""
            if cmd=="PASS":
                if st["registered"]:
                    await send(writer,f":huddle 462 {st.get('nick') or '*'} :You may not reregister"); continue
                if not a:
                    await send(writer,":huddle 461 * PASS :Not enough parameters"); continue
                st["token"]=a
                st["valid"]=core.db().execute("SELECT 1 FROM tokens WHERE token=?",(a,)).fetchone() is not None
                if not st["valid"]:
                    await send(writer,f":huddle 464 {st.get('nick') or '*'} :Password incorrect")
                await register_if_ready(writer,st)
            elif cmd=="NICK":
                import re
                if not a:
                    await send(writer,":huddle 431 * :No nickname given"); continue
                if len(a)>30 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-\[\]\\`^{}|]{0,29}",a):
                    await send(writer,":huddle 432 * :Erroneous nickname"); continue
                if st["registered"]:
                    await send(writer,f":huddle 462 {st['nick']} :You may not reregister"); continue
                if any(x[1]["nick"] and x[1]["nick"].lower()==a.lower() and x[0] is not writer for x in clients):
                    await send(writer,f":huddle 433 * {a} :Nickname is already in use")
                else:
                    st["nick"]=a
                    await register_if_ready(writer,st)
            elif cmd=="USER":
                if st["registered"]:
                    await send(writer,f":huddle 462 {st['nick']} :You may not reregister"); continue
                if not a:
                    await send(writer,":huddle 461 * USER :Not enough parameters"); continue
                st["user"]=a
                if not st["valid"]:
                    await send(writer,f":huddle 464 {st.get('nick') or '*'} :Password incorrect")
                await register_if_ready(writer,st)
            elif cmd=="PING":
                if a.startswith(":"):
                    token=a[1:] + ((" "+rest) if rest else "")
                else:
                    token=rest[1:] if rest.startswith(":") else (a or "huddle")
                await send(writer,f":huddle PONG huddle :{token.strip()}")
            elif cmd=="PONG":
                pass
            elif cmd=="QUIT":
                writer.close()
                try: await writer.wait_closed()
                except Exception: pass
                return
            elif cmd=="JOIN":
                if not st["registered"]:
                    await send(writer,":huddle 451 * :You have not registered"); continue
                chans=[x for x in a.split(",") if x]
                for channel in chans:
                    if not channel.startswith("#") or "/" not in channel:
                        await send(writer,f":huddle 403 {st['nick']} {channel} :No such channel"); continue
                    slug,cname=channel[1:].split("/",1)
                    row=core.db().execute("SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?",(slug,cname)).fetchone()
                    if not row:
                        await send(writer,f":huddle 403 {st['nick']} {channel} :No such channel"); continue
                    owner=core.db().execute("SELECT user_id FROM tokens WHERE token=?",(st["token"],)).fetchone()
                    if row["is_archived"] or row["is_private"] and (not owner or not core.is_ch_member(owner["user_id"],row["id"])):
                        await send(writer,f":huddle 403 {st['nick']} {channel} :No such channel"); continue
                    st["joined"].add(row["id"])
                    st["seen"][row["id"]]=core.head(row["id"])
                    owner=core.db().execute("SELECT user_id FROM tokens WHERE token=?",(st["token"],)).fetchone()
                    if owner:
                        if not core.role_of(owner["user_id"],row["workspace_id"]):
                            with core.tx() as c:
                                c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(row["workspace_id"],owner["user_id"],"member",core.now()))
                        if not core.is_ch_member(owner["user_id"],row["id"]):
                            with core.tx() as c:
                                c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(row["id"],owner["user_id"],core.now()))
                                core.emit(c,row["id"],"member.joined",{"user_id":owner["user_id"]})
                    names=core.db().execute("SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=? ORDER BY u.id",(row["id"],)).fetchall()
                    nicks=" ".join([x["username"] for x in names if x["username"] != st["nick"]]+[st["nick"]])
                    await send(writer,f":{st['nick']}!{st["user"]}@huddle JOIN {channel}")
                    await send(writer,f":huddle 353 {st['nick']} = {channel} :{nicks}")
                    await send(writer,f":huddle 366 {st['nick']} {channel} :End of /NAMES list")
            elif cmd=="NAMES":
                if not st["registered"]:
                    await send(writer,":huddle 451 * :You have not registered"); continue
                names=[]
                if a.startswith("#") and "/" in a:
                    sl,cn=a[1:].split("/",1)
                    rr=core.db().execute("SELECT c.id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?",(sl,cn)).fetchone()
                    if rr:
                        names=[x["username"] for x in core.db().execute("SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=? ORDER BY u.id",(rr["id"],)).fetchall()]
                        for other,ost in clients:
                            if other is not writer and rr["id"] in ost.get("joined",set()) and ost.get("nick") and ost["nick"] not in names:
                                names.append(ost["nick"])
                await send(writer,f":huddle 353 {st['nick'] or '*'} = {a} :"+ " ".join(names))
                await send(writer,f":huddle 366 {st['nick'] or '*'} {a} :End of /NAMES list")
            elif cmd=="WHO" or cmd=="LIST" or cmd=="TOPIC" or cmd=="MODE":
                if not st["registered"]:
                    await send(writer,":huddle 451 * :You have not registered"); continue
                if st["registered"] and cmd=="TOPIC":
                    await send(writer,f":huddle 331 {st['nick']} {a} :No topic is set")
            elif cmd=="PRIVMSG":
                if not st["registered"]:
                    await send(writer,":huddle 451 * :You have not registered"); continue
                if not a: continue
                body=rest[1:] if rest.startswith(":") else rest
                if not a.startswith("#"):
                    await send(writer,f":huddle 401 {st['nick']} {a} :No such nick/channel"); continue
                if "/" not in a: continue
                slug,cname=a[1:].split("/",1)
                row=core.db().execute("SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?",(slug,cname)).fetchone()
                owner=core.db().execute("SELECT user_id FROM tokens WHERE token=?",(st["token"],)).fetchone()
                if not row or not owner: continue
                if row["id"] not in st["joined"]:
                    await send(writer,f":huddle 404 {st['nick']} {a} :Cannot send to channel"); continue
                with core.tx() as c:
                    cur=c.execute("INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)",(row["id"],owner["user_id"],body,core.now()))
                    m=c.execute("SELECT * FROM messages WHERE id=?",(cur.lastrowid,)).fetchone()
                    core.resolve_mentions(c,cur.lastrowid,body,owner["user_id"],row["workspace_id"])
                    m=c.execute("SELECT * FROM messages WHERE id=?",(cur.lastrowid,)).fetchone()
                    eid,_=core.emit(c,row["id"],"message.created",{"message":core.message_obj(m,c)})
                    c.execute("UPDATE messages SET event_id=? WHERE id=?",(eid,cur.lastrowid))
            else:
                await send(writer,f":huddle 421 {st['nick'] or '*'} {cmd} :Unknown command")
    finally:
        try:
            clients.remove((writer,st))
        except ValueError:
            pass; writer.close()
        try: await writer.wait_closed()
        except Exception: pass

async def main():
    server=await asyncio.start_server(client,"0.0.0.0",6667)
    async with server: await server.serve_forever()

if __name__=="__main__": asyncio.run(main())

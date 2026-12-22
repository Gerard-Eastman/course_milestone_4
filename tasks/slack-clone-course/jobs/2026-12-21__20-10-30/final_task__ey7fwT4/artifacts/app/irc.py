import asyncio,re,sqlite3
DB="/app/data/huddle.db"
IRC_CLIENTS={}
LAST=0
async def send(w,x): w.write((x+"\r\n").encode()); await w.drain()
async def client(r,w):
    nick="*"; ident="ircuser"; passed=False; good=False; user=False; registered=False; uid=None
    try:
        while True:
            raw=await r.readline()
            if not raw: break
            line=raw.decode(errors="ignore").rstrip("\r\n")
            if not line: break
            if line.startswith(":") and " " in line: line=line.split(" ",1)[1]
            parts=line.split(" ",1); cmd=parts[0].upper(); tail=parts[1] if len(parts)>1 else ""
            args=tail.split(" ",1) if tail else []
            if cmd=="PASS":
                if registered: await send(w,f":huddle 462 {nick} :You may not reregister"); continue
                if len(args)!=1: await send(w,f":huddle 461 {nick} PASS :Not enough parameters"); continue
                passed=True
                try:
                    c=sqlite3.connect(DB); z=c.execute("SELECT user_id FROM tokens WHERE token=?",(args[0],)).fetchone(); c.close()
                except Exception: z=None
                good=bool(z); uid=int(z[0]) if z else None
                if not good: await send(w,":huddle 464 * :Password incorrect")
            elif cmd=="NICK":
                if not args:
                    await send(w,f":huddle 431 {nick} :No nickname given"); continue
                n=args[0]
                if registered and n==nick:
                    await send(w,f":huddle 433 {nick} {n} :Nickname is already in use"); continue
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,29}",n): await send(w,f":huddle 432 {nick} {n or '*'} :Erroneous nickname")
                else: nick=n
            elif cmd=="USER":
                if registered:
                    await send(w,f":huddle 462 {nick} :You may not reregister")
                elif not args: await send(w,f":huddle 461 {nick} USER :Not enough parameters")
                else: ident=args[0]; user=True
            elif cmd=="PING":
                token=tail[1:] if tail.startswith(":") else tail.split(" ",1)[0] if tail else ""
                await send(w,f":huddle PONG huddle :{token}")
            elif cmd=="PONG": pass
            elif cmd=="QUIT": break
            elif not registered and cmd in ("JOIN","NAMES","WHO","LIST","PRIVMSG","MODE","TOPIC"):
                await send(w,f":huddle 451 {nick} :You have not registered")
            elif not registered:
                await send(w,f":huddle 421 {nick} {cmd} :Unknown command")
            elif cmd in ("NAMES","WHO","LIST","TOPIC","MODE"):
                await send(w,f":huddle 323 {nick} :End of command")
            elif cmd=="PRIVMSG":
                if not args or len(args)<2:
                    await send(w,f":huddle 461 {nick} PRIVMSG :Not enough parameters"); continue
                target=args[0]; body=args[1].lstrip(":")
                if not target.startswith("#") or "/" not in target:
                    await send(w,f":huddle 403 {nick} {target} :No such channel"); continue
                slug,name=target[1:].split("/",1)
                c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
                row=c.execute("SELECT ch.*,ws.slug FROM channels ch JOIN workspaces ws ON ws.id=ch.workspace_id WHERE ws.slug=? AND ch.name=? AND ch.is_dm=0",(slug,name)).fetchone()
                if not row:
                    await send(w,f":huddle 403 {nick} {target} :No such channel"); c.close(); continue
                if not uid or not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(row["id"],uid)).fetchone():
                    await send(w,f":huddle 404 {nick} {target} :Cannot send to channel"); c.close(); continue
                now=__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
                try:
                    c.execute("BEGIN IMMEDIATE")
                    eid=int(c.execute("SELECT COALESCE(MAX(event_id),0)+1 n FROM events WHERE channel_id=?",(row["id"],)).fetchone()["n"])
                    cur=c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)",(row["id"],uid,body,None,now,eid))
                    mid=cur.lastrowid
                    u=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
                    author={"id":uid,"username":u["username"],"display_name":u["display_name"],"timezone":u["timezone"],"avatar_url":u["avatar_url"],"status_text":u["status_text"],"status_emoji":u["status_emoji"]}
                    payload=__import__("json").dumps({"type":"message.created","event_id":eid,"channel_id":int(row["id"]),"message":{"id":int(mid),"channel_id":int(row["id"]),"author_id":uid,"author":author,"body":body,"parent_id":None,"reply_count":0,"created_at":now,"edited_at":None,"files":[],"reactions":[],"mentions":[]}})
                    c.execute("INSERT INTO events(channel_id,event_id,kind,payload) VALUES(?,?,?,?)",(row["id"],eid,"message.created",payload))
                    c.execute("COMMIT")
                except Exception:
                    c.execute("ROLLBACK")
                c.close()
            elif cmd=="JOIN":
                target=args[0] if args else ""
                if "," in target or not target.startswith("#") or "/" not in target:
                    await send(w,f":huddle 403 {nick} {target} :No such channel"); continue
                slug,name=target[1:].split("/",1)
                c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
                row=c.execute("SELECT ch.* FROM channels ch JOIN workspaces ws ON ws.id=ch.workspace_id WHERE ws.slug=? AND ch.name=?",(slug,name)).fetchone()
                if not row: await send(w,f":huddle 403 {nick} {target} :No such channel"); c.close(); continue
                if row["is_private"] and not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(row["id"],uid or -1)).fetchone():
                    await send(w,f":huddle 403 {nick} {target} :Cannot join channel"); c.close(); continue
                if uid:
                    c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,datetime('now'))",(row["id"],uid)); c.commit()
                IRC_CLIENTS.setdefault(row["id"],set()).add((w,nick,ident))
                await send(w,f":{nick}!{ident}@huddle JOIN {target}")
                await send(w,f":huddle 353 {nick} = {target} :{nick}")
                await send(w,f":huddle 366 {nick} {target} :End of /NAMES list."); c.close()
            elif registered: await send(w,f":huddle 421 {nick} {cmd} :Unknown command")
            if not registered and user and passed:
                if good:
                    registered=True
                    for code,text in (("001","Welcome"),("002","Your host"),("003","Created"),("004","huddle"),("005","CHANTYPES=#"),("422","No MOTD")): await send(w,f":huddle {code} {nick} :{text}")
                elif not good: pass
            elif not registered and user and not passed:
                pass
    finally:
        for group in list(IRC_CLIENTS.values()):
            group_copy=set(group)
            for item in group_copy:
                if item[0] is w: group.discard(item)
        w.close()
        try: await w.wait_closed()
        except: pass
async def bridge():
    global LAST
    while True:
        try:
            c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
            rows=c.execute("SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq",(LAST,)).fetchall()
            for row in rows:
                LAST=row["seq"]
                if row["channel_id"]==0: continue
                try: frame=__import__("json").loads(row["payload"])
                except: continue
                if frame.get("type") not in ("message.created","message.reply"): continue
                m=frame.get("message",{}); body=m.get("body","")
                ch=c.execute("SELECT ch.name,ws.slug FROM channels ch JOIN workspaces ws ON ws.id=ch.workspace_id WHERE ch.id=?",(row["channel_id"],)).fetchone()
                a=c.execute("SELECT username FROM users WHERE id=?",(m.get("author_id"),)).fetchone()
                if not ch or not a: continue
                target="#%s/%s"%(ch["slug"],ch["name"])
                for group in list(IRC_CLIENTS.values()):
                    for sock,nick,ident in list(group):
                        try: await send(sock,":%s!%s@huddle PRIVMSG %s :%s"%(a["username"],a["username"],target,body))
                        except: pass
            c.close()
        except: pass
        await asyncio.sleep(.1)
async def main():
    s=await asyncio.start_server(client,"0.0.0.0",6667)
    asyncio.create_task(bridge())
    async with s: await s.serve_forever()
asyncio.run(main())

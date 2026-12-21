import asyncio, sqlite3, datetime
DB="/app/data/huddle.db"
clients=[]
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def conn():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
async def send(writer,line):
    if not writer.is_closing():
        writer.write((line+"\r\n").encode()); await writer.drain()
async def event_loop():
    seen={}
    while True:
        c=conn()
        try:
            rows=c.execute("""SELECT e.*,w.slug,c.name FROM events e
              JOIN channels c ON c.id=e.channel_id JOIN workspaces w ON w.id=c.workspace_id
              WHERE e.kind IN ('message.created','message.reply') ORDER BY e.seq""").fetchall()
            for e in rows:
                if seen.get(e["channel_id"],0)>=e["event_id"]: continue
                seen[e["channel_id"]]=e["event_id"]
                import json
                payload=json.loads(e["payload"]); m=payload.get("message") or {}
                body=m.get("body",""); author=m.get("author") or {}
                nick=author.get("username","user")
                target="#%s/%s"%(e["slug"],e["name"])
                dead=[]
                for item in list(clients):
                    if item["channels"].get(e["channel_id"]) and item["user_id"]!=m.get("author_id"):
                        try: await send(item["writer"],f":{nick}!{nick}@huddle PRIVMSG {target} :{body}")
                        except Exception: dead.append(item)
                for item in dead:
                    if item in clients: clients.remove(item)
        finally: c.close()
        await asyncio.sleep(.08)
async def client(reader,writer):
    state={"writer":writer,"user_id":None,"nick":"*","channels":{}}
    clients.append(state)
    try:
        while not reader.at_eof():
            line=(await reader.readline()).decode(errors="replace").rstrip("\r\n")
            if not line: continue
            parts=line.split(" ",2); cmd=parts[0].upper()
            if cmd=="PASS":
                c=conn(); r=c.execute("SELECT user_id FROM tokens WHERE token=?",(parts[1] if len(parts)>1 else "",)).fetchone(); c.close()
                if r: state["user_id"]=int(r["user_id"])
                else: await send(writer,":huddle 464 * :Password incorrect")
            elif cmd=="NICK":
                state["nick"]=parts[1] if len(parts)>1 else "*"
                if state["user_id"] is not None:
                    n=state["nick"]
                    for code,text in [("001","Welcome to Huddle"),("002","Huddle server"),("003","Created"),("004","huddle 1 o o"),("005","CHANTYPES=#")]:
                        await send(writer,f":huddle {code} {n} :{text}")
                    await send(writer,f":huddle 422 {n} :MOTD File is missing")
            elif cmd=="USER":
                pass
            elif cmd=="PING":
                await send(writer,":"+((parts[1] if len(parts)>1 else "huddle"))+" PONG")
            elif cmd=="JOIN" and len(parts)>1 and state["user_id"] is not None:
                target=parts[1]; bits=target[1:].split("/",1) if target.startswith("#") else []
                c=conn()
                r=c.execute("""SELECT c.*,w.slug,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id
                    WHERE w.slug=? AND c.name=?""",tuple(bits) if len(bits)==2 else ("","")).fetchone()
                allowed=False
                if r:
                    in_channel=c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(r["id"],state["user_id"])).fetchone() is not None
                    in_workspace=c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(r["workspace_id"],state["user_id"])).fetchone() is not None
                    if in_channel:
                        allowed=True
                    elif not r["is_private"] and r["join_mode"]=="open":
                        c.execute("INSERT OR IGNORE INTO members(workspace_id,user_id,role,joined_at) VALUES(?,?,?,?)",(r["workspace_id"],state["user_id"],"member",now()))
                        c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(r["id"],state["user_id"],now()))
                        c.commit(); allowed=True
                if not r or not allowed:
                    await send(writer,f":huddle 403 {state['nick']} {target} :No such channel")
                else:
                    state["channels"][int(r["id"])]=target
                    await send(writer,f":{state['nick']}!{state['nick']}@huddle JOIN {target}")
                    names=[state["nick"]]
                    for z in c.execute("SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=? AND u.id<>?",(r["id"],state["user_id"])).fetchall(): names.append(z["username"])
                    await send(writer,f":huddle 353 {state['nick']} = {target} :"+(" ".join(names)))
                    await send(writer,f":huddle 366 {state['nick']} {target} :End of NAMES list")
                c.close()
            elif cmd=="PRIVMSG" and len(parts)>2 and state["user_id"] is not None:
                target=parts[1]; body=parts[2][1:] if parts[2].startswith(":") else parts[2]
                cid=next((k for k,v in state["channels"].items() if v==target),None)
                if cid:
                    c=conn(); c.execute("INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)",(cid,state["user_id"],body,now())); c.commit(); c.close()
            elif cmd=="QUIT":
                break
            elif cmd in ("NAMES","WHO","LIST","TOPIC","MODE"):
                pass
            else:
                await send(writer,f":huddle 421 {state['nick']} {cmd} :Unknown command")
    finally:
        if state in clients: clients.remove(state)
        writer.close(); await writer.wait_closed()
async def main():
    asyncio.create_task(event_loop())
    server=await asyncio.start_server(client,"0.0.0.0",6667)
    async with server: await server.serve_forever()
asyncio.run(main())

import asyncio, json, re, sqlite3, sys
sys.path.insert(0, "/app")
from core import db, now, emit, message_obj

CLIENTS=[]
LAST=0
DB="/app/data/huddle.db"

async def send(w,line):
    try:
        w.write((line+"\r\n").encode()); await w.drain()
    except Exception: pass

def channel(c,name):
    m=re.fullmatch(r"#([^/]+)/([a-z0-9-]+)",name or "")
    if not m: return None
    return c.execute("SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?",(m.group(1),m.group(2))).fetchone()

async def tail():
    global LAST
    c=db(); LAST=c.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]; c.close()
    while True:
        try:
            c=db(); rows=c.execute("SELECT seq,channel_id,payload FROM events WHERE seq>? ORDER BY seq",(LAST,)).fetchall()
            for r in rows:
                LAST=r["seq"]
                try: p=json.loads(r["payload"])
                except: continue
                if p.get("type")!="message.created": continue
                m=p.get("message") or {}; a=m.get("author") or {}
                ch=c.execute("SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?",(r["channel_id"],)).fetchone()
                if not ch: continue
                name=f"#{ch['slug']}/{ch['name']}"; body=m.get("body",""); nick=a.get("username","user")
                for x in list(CLIENTS):
                    if name in x["joined"] and x["w"] not in (None,):
                        await send(x["w"],f":{nick}!{x['user']}@huddle PRIVMSG {name} :{body}")
            c.close()
        except Exception: pass
        await asyncio.sleep(.05)

async def client(r,w):
    state={"w":w,"token":None,"nick":None,"user":"chkuser","registered":False,"joined":set()}
    CLIENTS.append(state)
    async def numeric(code,target,text): await send(w,f":huddle {code} {target} :{text}")
    try:
      while True:
        raw=await r.readline()
        if not raw: break
        line=raw.decode(errors="ignore").rstrip("\r\n")
        if not line: continue
        if line.startswith(":"):
            line=line.split(" ",1)[1] if " " in line else ""
        parts=line.split(" ",2); cmd=parts[0].upper() if parts else ""; arg=parts[1] if len(parts)>1 else ""
        rest=parts[2] if len(parts)>2 else ""
        if cmd=="PASS":
            if state["registered"]:
                await numeric("462",state["nick"] or "*","You may not reregister")
                continue
            if len(parts)<2 or not arg:
                await numeric("461",state["nick"] or "*","PASS :Not enough parameters")
                continue
            state["token"]=arg
            c=db(); ok=c.execute("SELECT 1 FROM tokens WHERE token=?",(arg,)).fetchone() is not None; c.close()
            if not ok: await numeric("464",state["nick"] or "*", "Password incorrect")
        elif cmd=="NICK":
            if not arg:
                await numeric("431","*","No nickname given")
                continue
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_\\-]{0,29}",arg):
                await send(w,f":huddle 432 * {arg} :Erroneous nickname")
                continue
            state["nick"]=arg
        elif cmd=="USER":
            if state["registered"]:
                await numeric("462",state["nick"] or "*","You may not reregister")
                continue
            if len(parts)<2 or not parts[1]:
                await numeric("461","*","USER :Not enough parameters")
                continue
            state["user"]=parts[1]
            if not state["token"]:
                await numeric("464",state["nick"] or "*","Password required")
            elif state["token"] and state["nick"] and not state["registered"]:
                c=db(); ok=c.execute("SELECT 1 FROM tokens WHERE token=?",(state["token"],)).fetchone() is not None; c.close()
                if ok:
                    state["registered"]=True
                    for code,text in (("001","Welcome"),("002","Your host is huddle"),("003","This server"),("004","huddle huddle"),("005","CHANTYPES=#")): await numeric(code,state["nick"],text)
                    await numeric("422",state["nick"],"MOTD File is missing")
        elif cmd=="PING":
            mark=(arg + (" "+rest if rest else "")).strip()
            if mark.startswith(":"): mark=mark[1:]
            await send(w,f":huddle PONG huddle :{mark}")
        elif cmd=="QUIT": break
        elif cmd in ("JOIN","NAMES"):
            if not state["registered"]:
                await numeric("451",state["nick"] or "*","You have not registered")
                continue
            if cmd=="NAMES":
                await send(w,f":huddle 353 {state["nick"]} = {arg} :{state["nick"]}")
                await send(w,f":huddle 366 {state["nick"]} {arg} :End of NAMES")
                continue
            if "," in arg:
                await send(w,f":huddle 403 {state["nick"] or "*"} {arg} :No such channel")
                continue
            c=db(); row=channel(c,arg); ok=False
            if row and not row["is_archived"]:
                uid=c.execute("SELECT user_id FROM tokens WHERE token=?",(state["token"],)).fetchone()
                uid=uid[0] if uid else 0
                ok=bool(c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(row["id"],uid)).fetchone() or (not row["is_private"] and c.execute("SELECT 1 FROM members WHERE workspace_id=? AND user_id=?",(row["workspace_id"],uid)).fetchone()))
            if ok:
                uidrow=c.execute("SELECT user_id FROM tokens WHERE token=?",(state["token"],)).fetchone()
                uid=uidrow[0] if uidrow else 0
                if not c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(row["id"],uid)).fetchone():
                    with c:
                        c.execute("BEGIN IMMEDIATE")
                        c.execute("INSERT INTO channel_members(channel_id,user_id,joined_at) VALUES(?,?,?)",(row["id"],uid,now()))
                        ur=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
                        emit(c,row["id"],"member.joined",{"user_id":uid,"user":{"id":uid,"username":state["user"],"display_name":state["user"],"timezone":"UTC","avatar_url":"","status_text":"","status_emoji":""}})
                        c.commit()
                state["joined"].add(arg); await send(w,f":{state['nick']}!{state['user']}@huddle JOIN {arg}"); await send(w,f":huddle 353 {state['nick']} = {arg} :{state['nick']}"); await send(w,f":huddle 366 {state['nick']} {arg} :End of NAMES")
            else: await send(w,f":huddle 403 {state["nick"] or "*"} {arg} :No such channel")
            c.close()
        elif cmd=="PRIVMSG":
            if not state["registered"]:
                await numeric("451",state["nick"] or "*","You have not registered")
                continue
            target=arg; body=rest[1:] if rest.startswith(":") else rest
            if target not in state["joined"]: await numeric("404",state["nick"] or "*","Cannot send to channel"); continue
            c=db(); row=channel(c,target)
            if not row: c.close(); await numeric("403",state["nick"] or "*","No such channel"); continue
            uid=c.execute("SELECT user_id FROM tokens WHERE token=?",(state["token"],)).fetchone()[0]
            with c:
                c.execute("BEGIN IMMEDIATE")
                mid=c.execute("INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)",(row["id"],uid,body,now())).lastrowid
                from core import resolve_mentions
                for mentioned in resolve_mentions(c,body,row["id"],uid):
                    c.execute("INSERT OR IGNORE INTO mentions(message_id,user_id) VALUES(?,?)",(mid,mentioned))
                mr=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
                emit(c,row["id"],"message.created",{"message":message_obj(c,mr)})
                c.commit()
            c.close()
        elif cmd in ("NAMES","WHO","LIST","TOPIC","MODE"):
            if cmd=="NAMES": await send(w,f":huddle 353 {state['nick']} = {arg} :{state['nick']}"); await send(w,f":huddle 366 {state['nick']} {arg} :End of NAMES")
        elif cmd=="PONG":
            continue
        elif cmd not in ("","USER"):
            await send(w,f":huddle 421 {state["nick"] or "*"} {cmd} :Unknown command")
    finally:
      if state in CLIENTS: CLIENTS.remove(state); w.close(); await w.wait_closed()

async def main():
    server=await asyncio.start_server(client,"0.0.0.0",6667)
    await asyncio.gather(tail(), server.serve_forever())
asyncio.run(main())

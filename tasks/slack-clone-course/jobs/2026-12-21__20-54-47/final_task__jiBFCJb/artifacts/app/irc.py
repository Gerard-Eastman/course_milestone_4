import asyncio, os, re, sys
from core import getdb, tx, now, role_of, is_ch_member, emit, user_obj
HOST="0.0.0.0"; PORT=6667
CONNS=[]
PARENT=os.getppid()
def parse_line(line):
    line=line.rstrip("\r\n")
    if not line:return None,[]
    if line.startswith(":"):
        line=line.split(" ",1)[1] if " " in line else ""
    if " :" in line:
        a,b=line.split(" :",1); parts=a.split(); parts.append(b)
    else: parts=line.split()
    return (parts[0].upper(),parts[1:]) if parts else None
async def send(w,s): w.write((":huddle "+s+"\r\n").encode()); await w.drain()
async def raw(w,s): w.write((s+"\r\n").encode()); await w.drain()
def target(st): return st["nick"] or "*"
def prefix(st): return f'{st["nick"]}!{st["user"]}@huddle'
def find_channel(name):
    if not isinstance(name,str) or not name.startswith("#") or "/" not in name[1:]: return None
    slug,cname=name[1:].split("/",1)
    return getdb().execute("SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0",(slug,cname)).fetchone()
async def register(st,w):
    if st["registered"]: return
    if not (st["nick"] and st["user"]):
        return
    if not st["userrow"]:
        await send(w,f"464 {target(st)} :Password incorrect")
        return
    st["registered"]=True; n=st["nick"]; u=st["user"]
    for x in [f"001 {n} :Welcome to the Huddle IRC gateway {n}!{u}@huddle",f"002 {n} :Your host is huddle",f"003 {n} :This server was created today",f"004 {n} huddle huddle-1.0 o nt",f"005 {n} CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server",f"422 {n} :MOTD File is missing"]: await send(w,x)
async def names(st,w,ch,name):
    vals=[]
    for x in list(CONNS):
        if x["registered"] and ch["id"] in x["joined"]: vals.append(x["nick"])
    await send(w,f"353 {target(st)} = {name} :"+ " ".join(vals)); await send(w,f"366 {target(st)} {name} :End of /NAMES list")
async def join(st,w,namestr):
    for name in namestr.split(","):
        ch=find_channel(name); c=getdb()
        if not ch or ch["is_archived"] or ch["is_private"] or ch["is_dm"] or role_of(c,ch["workspace_id"],st["userrow"]["id"])=="guest":
            await send(w,f"403 {target(st)} {name} :No such channel"); continue
        role=role_of(c,ch["workspace_id"],st["userrow"]["id"])
        if not is_ch_member(c,ch["id"],st["userrow"]["id"]):
            if role is None:
                ww=c.execute("SELECT join_mode FROM workspaces WHERE id=?",(ch["workspace_id"],)).fetchone()
                if not ww or ww["join_mode"]!="open": await send(w,f"403 {target(st)} {name} :No such channel"); continue
                with tx() as c:
                    c.execute("INSERT OR IGNORE INTO members VALUES(?,?,?,?)",(ch["workspace_id"],st["userrow"]["id"],"member",now()))
                    c.execute("INSERT OR IGNORE INTO channel_members VALUES(?,?,?)",(ch["id"],st["userrow"]["id"],now()))
            else:
                with tx() as c:
                    c.execute("INSERT OR IGNORE INTO channel_members VALUES(?,?,?)",(ch["id"],st["userrow"]["id"],now()))
                    if c.execute("SELECT changes()").fetchone()[0]:
                        emit(c,ch["id"],"member.joined",{"user_id":st["userrow"]["id"],"user":user_obj(st["userrow"])})
        st["joined"][ch["id"]]=name
        await raw(w,f":{prefix(st)} JOIN {name}"); await names(st,w,ch,name)
async def handle(r,w):
    st={"userrow":None,"nick":None,"user":"","registered":False,"joined":{}}
    CONNS.append(st)
    try:
        while True:
            line=await r.readline()
            if not line: break
            p=parse_line(line.decode(errors="replace"))
            if not p: continue
            cmd,args=p
            if cmd=="PASS":
                if st["registered"]:
                    await send(w,f"462 {st['nick']} :You may not reregister"); continue
                if not args: await send(w,"461 * PASS :Not enough parameters"); continue
                u=getdb().execute("SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?",(args[0],)).fetchone()
                if not u: await send(w,"464 * :Password incorrect")
                else: st["userrow"]=u; await register(st,w)
            elif cmd=="NICK":
                if not args: await send(w,f"431 {target(st)} :No nickname given"); continue
                n=args[0]
                allowed="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-[]\\^{}|`"
                if not (1<=len(n)<=30 and all(ch in allowed for ch in n)): await send(w,f"432 {target(st)} {n} :Erroneous nickname"); continue
                if any(x is not st and x["nick"] and x["nick"].lower()==n.lower() for x in CONNS): await send(w,f"433 {target(st)} {n} :Nickname is already in use"); continue
                old=st["nick"]; st["nick"]=n
                if st["registered"] and old: await raw(w,f":{old}!{st['user']}@huddle NICK :{n}")
                else: await register(st,w)
            elif cmd=="USER":
                if st["registered"]: await send(w,f"462 {st['nick']} :You may not reregister"); continue
                if not args: await send(w,"461 * USER :Not enough parameters"); continue
                st["user"]=args[0]; await register(st,w)
            elif cmd=="PASS" or cmd=="USER": pass
            elif cmd=="PING":
                await send(w,"PONG huddle :"+(args[0] if args else ""))
            elif cmd=="PONG": pass
            elif cmd=="QUIT": break
            elif cmd not in ("JOIN","PRIVMSG","NAMES","WHO","LIST","TOPIC","MODE"):
                await send(w,f"421 {target(st)} {cmd} :Unknown command")
            elif not st["registered"]:
                await send(w,f"451 {target(st)} :You have not registered")
            elif cmd=="JOIN":
                if not args: await send(w,f"461 {target(st)} JOIN :Not enough parameters")
                else: await join(st,w,args[0])
            elif cmd=="NAMES":
                if not args: await send(w,f"366 {target(st)} * :End of /NAMES list")
                else:
                    ch=find_channel(args[0])
                    if ch and ch["id"] in st["joined"]: await names(st,w,ch,args[0])
                    else: await send(w,f"366 {target(st)} {args[0]} :End of /NAMES list")
            elif cmd=="WHO": await send(w,f"315 {target(st)} {(args[0] if args else '*')} :End of /WHO list")
            elif cmd=="LIST":
                await send(w,f"321 {target(st)} Channel :Users Name")
                for cid,n in st["joined"].items():
                    ch=getdb().execute("SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?",(cid,)).fetchone()
                    cnt=getdb().execute("SELECT COUNT(*) n FROM channel_members WHERE channel_id=?",(cid,)).fetchone()["n"]
                    await send(w,f"322 {target(st)} #{ch['slug']}/{ch['name']} {cnt} :{ch['topic']}")
                await send(w,f"323 {target(st)} :End of /LIST")
            elif cmd in ("TOPIC","MODE"):
                if not args: await send(w,f"461 {target(st)} {cmd} :Not enough parameters"); continue
                if cmd=="MODE" and not args[0].startswith("#"): await send(w,f"221 {target(st)} +i"); continue
                ch=find_channel(args[0])
                if not ch or ch["id"] not in st["joined"]: await send(w,f"403 {target(st)} {args[0]} :No such channel"); continue
                if cmd=="MODE": await send(w,f"324 {target(st)} {args[0]} +nt")
                elif ch["topic"]: await send(w,f"332 {target(st)} {args[0]} :{ch['topic']}")
                else: await send(w,f"331 {target(st)} {args[0]} :No topic is set")
            elif cmd=="PRIVMSG":
                pass
    finally:
        
        if st in CONNS:
            CONNS.remove(st)
        try: w.close(); await w.wait_closed()
        except: pass
async def main():
    async def guard():
        while True:
            await asyncio.sleep(.1)
            if os.getppid()!=PARENT: os._exit(0)
    asyncio.create_task(guard())
    server=await asyncio.start_server(handle,HOST,PORT,reuse_address=True)
    async with server: await server.serve_forever()
if __name__=="__main__": asyncio.run(main())

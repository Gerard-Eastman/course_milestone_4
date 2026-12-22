import asyncio, os
HOST="127.0.0.1"; PORT=6379; CHANNEL="huddle"; RETRY=.5; NODE=os.environ.get("NODE_ID","0")
PENDING=None; WAKE=None; PUB=None
def resp(parts):
    return ("*%d\r\n"%len(parts))+"".join("$%d\r\n%s\r\n"%(len(str(x).encode()),x) for x in parts)
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    while True:
        await PENDING.wait(); PENDING.clear()
        try:
            if PUB is None: PUB=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            PUB[1].write(resp(["PUBLISH",CHANNEL,NODE]).encode()); await PUB[1].drain()
            reply=await asyncio.wait_for(PUB[0].readline(),1)
            if not reply: raise ConnectionError("redis publisher closed")
        except Exception:
            if PUB:
                try: PUB[1].close()
                except Exception: pass
            PUB=None; await asyncio.sleep(RETRY)
async def subscriber():
    while True:
        r=None; w=None
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            w.write(resp(["SUBSCRIBE",CHANNEL]).encode()); await w.drain()
            first=await asyncio.wait_for(r.read(4096),1)
            if not first: raise ConnectionError("subscribe closed")
            if WAKE is not None: WAKE.set()
            while True:
                data=await r.read(4096)
                if not data: raise ConnectionError("redis closed")
                if WAKE is not None: WAKE.set()
        except Exception:
            if w is not None:
                try: w.close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,WAKE
    WAKE=wake; PENDING=asyncio.Event()
    return asyncio.create_task(publisher()),asyncio.create_task(subscriber())

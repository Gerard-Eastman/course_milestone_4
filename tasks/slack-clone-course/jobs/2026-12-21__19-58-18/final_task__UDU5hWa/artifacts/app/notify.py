import asyncio, os
HOST="127.0.0.1"; PORT=6379; CHANNEL="huddle"; RETRY=0.5; NODE=os.getenv("NODE_ID","0")
PENDING=None; PUB=None; SUB=None
def resp(parts):
    out="*"+str(len(parts))+"\r\n"
    for p in parts:
        b=str(p).encode(); out+="$"+str(len(b))+"\r\n"+str(p)+"\r\n"
    return out.encode()
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if PUB is None: PUB=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            PUB[1].write(resp(["PUBLISH",CHANNEL,NODE])); await PUB[1].drain()
            line=await asyncio.wait_for(PUB[0].readline(),1)
            if not line: raise ConnectionError()
        except Exception:
            if PUB:
                try: PUB[1].close()
                except Exception: pass
            PUB=None
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        conn=None
        try:
            conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            conn[1].write(resp(["SUBSCRIBE",CHANNEL])); await conn[1].drain()
            while True:
                data=await conn[0].read(4096)
                if not data: raise ConnectionError()
                wake()
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,PUB,SUB
    PENDING=asyncio.Event()
    PUB=SUB=None
    a=asyncio.create_task(publisher()); b=asyncio.create_task(subscriber(wake))
    return a,b

import asyncio, os
HOST="127.0.0.1"; PORT=6379; CHANNEL="huddle"; RETRY=0.5; NODE=os.environ.get("NODE_ID","0")
PENDING=None; PUB=None; SUB=None
def resp(parts):
    out=f"*{len(parts)}\r\n".encode()
    for p in parts:
        b=str(p).encode(); out+=f"${len(b)}\r\n".encode()+b+b"\r\n"
    return out
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    conn=None
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if conn is None: conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            conn[1].write(resp(["PUBLISH",CHANNEL,NODE])); await conn[1].drain()
            await asyncio.wait_for(conn[0].readline(),1)
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            conn=None; PUB=None
            if PENDING is not None: PENDING.set()
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    global SUB
    while True:
        conn=None
        try:
            conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            SUB=conn
            conn[1].write(resp(["SUBSCRIBE",CHANNEL])); await conn[1].drain()
            while True:
                data=await conn[0].read(4096)
                if not data: raise ConnectionError()
                wake()
        except Exception:
            if conn: conn[1].close()
            SUB=None
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,PUB,SUB
    PENDING=asyncio.Event()
    PUB=asyncio.create_task(publisher())
    SUB=asyncio.create_task(subscriber(wake))
    return PUB,SUB

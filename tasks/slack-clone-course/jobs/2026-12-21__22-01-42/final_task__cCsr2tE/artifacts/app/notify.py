import asyncio,os
HOST='127.0.0.1'; PORT=6379; CHANNEL='huddle'; RETRY=.5; NODE=os.environ.get('NODE_ID','0')
PENDING=None; PUB=None; SUB=None
def resp(parts):
    out='*%d\r\n'%len(parts)
    for x in parts:
        b=str(x).encode()
        out+='$%d\r\n'%len(b)+b.decode()+'\r\n'
    return out.encode()
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    conn=None
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if conn is None:
                r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5); conn=(r,w); PUB=conn
            r,w=conn; w.write(resp(['PUBLISH',CHANNEL,NODE])); await w.drain()
            await asyncio.wait_for(r.readline(),1)
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            conn=None; PUB=None
            if PENDING is not None: PENDING.set()
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        conn=None
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5); conn=(r,w)
            w.write(resp(['SUBSCRIBE',CHANNEL])); await w.drain()
            while True:
                data=await r.read(4096)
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
    return asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake))

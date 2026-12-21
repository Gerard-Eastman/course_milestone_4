import asyncio, os
HOST='127.0.0.1'
PORT=6379
CHANNEL='huddle'
RETRY=.5
NODE=os.environ.get('NODE_ID','0')
PENDING=None
PUB=None
SUB=None
def resp(parts):
    out=f'*{len(parts)}\r\n'.encode()
    for p in parts:
        b=str(p).encode()
        out+=f'${len(b)}\r\n'.encode()+b+b'\r\n'
    return out
def publish():
    if PENDING is not None:
        PENDING.set()
async def publisher():
    global PUB
    while True:
        await PENDING.wait(); PENDING.clear()
        try:
            if PUB is None:
                r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5); PUB=(r,w)
            r,w=PUB; w.write(resp(['PUBLISH',CHANNEL,NODE])); await w.drain()
            line=await asyncio.wait_for(r.readline(),1)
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
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5); conn=w
            w.write(resp(['SUBSCRIBE',CHANNEL])); await w.drain()
            while True:
                b=await r.read(4096)
                if not b: raise ConnectionError()
                wake()
        except Exception:
            if conn:
                try: conn.close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING
    if PENDING is None: PENDING=asyncio.Event()
    return [asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake))]

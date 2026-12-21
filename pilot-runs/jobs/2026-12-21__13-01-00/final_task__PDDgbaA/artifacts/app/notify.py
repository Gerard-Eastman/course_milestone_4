import asyncio, os
HOST='127.0.0.1'; PORT=6379; CHANNEL='huddle'; RETRY=.5; NODE=os.environ.get('NODE_ID','0')
PENDING=None; TASKS=[]; WAKE=None; PUB=None
def resp(parts):
    out=f'*{len(parts)}\r\n'.encode()
    for p in parts:
        b=str(p).encode(); out+=b'$'+str(len(b)).encode()+b'\r\n'+b+b'\r\n'
    return out
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if PUB is None:
                r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5); PUB=(r,w)
            r,w=PUB; w.write(resp(['PUBLISH',CHANNEL,NODE])); await w.drain()
            await asyncio.wait_for(r.readline(),1)
        except Exception:
            if PUB:
                try: PUB[1].close()
                except Exception: pass
            PUB=None; await asyncio.sleep(RETRY)
async def subscriber():
    while True:
        r=w=None
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            w.write(resp(['SUBSCRIBE',CHANNEL])); await w.drain()
            while True:
                b=await r.read(4096)
                if not b: raise ConnectionError()
                WAKE.set()
        except Exception:
            if w:
                try: w.close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,WAKE,TASKS
    WAKE=wake; PENDING=asyncio.Event()
    TASKS=[asyncio.create_task(publisher()),asyncio.create_task(subscriber())]
    return TASKS

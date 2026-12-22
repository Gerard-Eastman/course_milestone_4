import asyncio,os
HOST='127.0.0.1'; PORT=6379; CHANNEL='huddle'; RETRY=.5; NODE=os.environ.get('NODE_ID','0')
PENDING=None; PUB=None; SUB=None
def resp(parts):
    return ('*%d\r\n'%len(parts))+''.join('$%d\r\n%s\r\n'%(len(str(x).encode()),x) for x in parts)
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if PUB is None: PUB=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            PUB[1].write(resp(['PUBLISH',CHANNEL,NODE]).encode()); await PUB[1].drain(); reply=await asyncio.wait_for(PUB[0].readline(),1)
            if not reply: raise ConnectionError('redis closed')
        except Exception:
            if PUB:
                try: PUB[1].close()
                except Exception: pass
            PUB=None; await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        r=w=None
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            w.write(resp(['SUBSCRIBE',CHANNEL]).encode()); await w.drain()
            while True:
                x=await r.read(4096)
                if not x: raise ConnectionError()
                wake()
        except Exception:
            if w:
                try:w.close()
                except Exception:pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,PUB,SUB
    PENDING=asyncio.Event(); PUB=None
    return (asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake)))

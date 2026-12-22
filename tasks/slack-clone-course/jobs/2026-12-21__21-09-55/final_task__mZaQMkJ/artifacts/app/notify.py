import asyncio, os
HOST='127.0.0.1'; PORT=6379; CHANNEL='huddle'; RETRY=.5; NODE=os.environ.get('NODE_ID','0')
PENDING=None
def resp(parts):
    out='*%d\r\n'%len(parts)
    for p in parts:
        b=str(p).encode(); out+='$%d\r\n'%len(b)+b.decode(errors='replace')+'\r\n'
    return out.encode()
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    conn=None
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if conn is None: conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            conn[1].write(resp(['PUBLISH',CHANNEL,NODE])); await conn[1].drain()
            line=await asyncio.wait_for(conn[0].readline(),1)
            if not line: raise ConnectionError()
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            conn=None
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        conn=None
        try:
            conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            conn[1].write(resp(['SUBSCRIBE',CHANNEL])); await conn[1].drain()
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
    global PENDING
    PENDING=asyncio.Event()
    return asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake))

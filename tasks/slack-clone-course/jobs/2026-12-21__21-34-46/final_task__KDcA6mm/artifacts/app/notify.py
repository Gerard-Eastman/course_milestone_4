import asyncio, os
HOST='127.0.0.1'
PORT=6379
CHANNEL='huddle'
RETRY=0.5
NODE=os.environ.get('NODE_ID','0')
PENDING=None
PUBTASK=None
SUBTASK=None
def resp(parts):
    out='*%d\r\n'%len(parts)
    for part in parts:
        b=str(part).encode()
        out+='$%d\r\n'%len(b)+b.decode(errors='replace')+'\r\n'
    return out.encode()
def publish():
    if PENDING is not None:
        PENDING.set()
async def publisher():
    conn=None
    while True:
        try:
            await PENDING.wait()
            PENDING.clear()
            if conn is None:
                r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
                conn=(r,w)
            r,w=conn
            w.write(resp(['PUBLISH',CHANNEL,NODE]))
            await w.drain()
            line=await asyncio.wait_for(r.readline(),1.0)
            if not line: raise ConnectionError()
        except asyncio.CancelledError:
            return
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            conn=None
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        r=w=None
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            w.write(resp(['SUBSCRIBE',CHANNEL]))
            await w.drain()
            while True:
                data=await r.read(4096)
                if not data: raise ConnectionError()
                wake()
        except asyncio.CancelledError:
            if w: w.close()
            return
        except Exception:
            if w:
                try: w.close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,PUBTASK,SUBTASK
    PENDING=asyncio.Event()
    PUBTASK=asyncio.create_task(publisher())
    SUBTASK=asyncio.create_task(subscriber(wake))
    return PUBTASK,SUBTASK

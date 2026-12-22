import asyncio, os
HOST='127.0.0.1'
PORT=6379
CHANNEL='huddle'
RETRY=0.5
NODE=os.environ.get('NODE_ID','0')
PENDING=None
PUB_CONN=None
WAKE=None
def resp(parts):
    out=f'*{len(parts)}\r\n'.encode()
    for part in parts:
        b=str(part).encode()
        out+=b'$'+str(len(b)).encode()+b'\r\n'+b+b'\r\n'
    return out
def publish():
    if PENDING is not None:
        PENDING.set()
async def publisher():
    global PUB_CONN
    while True:
        try:
            await PENDING.wait()
            PENDING.clear()
            if PUB_CONN is None:
                PUB_CONN=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            reader,writer=PUB_CONN
            writer.write(resp(['PUBLISH',CHANNEL,NODE]))
            await writer.drain()
            await asyncio.wait_for(reader.readline(),1)
        except Exception:
            if PUB_CONN:
                try: PUB_CONN[1].close()
                except Exception: pass
            PUB_CONN=None
            await asyncio.sleep(RETRY)
            if PENDING is not None:
                PENDING.set()
async def subscriber(wake):
    while True:
        conn=None
        try:
            reader,writer=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            conn=writer
            writer.write(resp(['SUBSCRIBE',CHANNEL]))
            await writer.drain()
            while True:
                data=await reader.read(4096)
                if not data: raise ConnectionError()
                wake()
        except Exception:
            if conn:
                try: conn.close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,WAKE
    WAKE=wake
    PENDING=asyncio.Event()
    return asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake))

import asyncio, os
HOST="127.0.0.1"; PORT=6379; CHANNEL="huddle"; RETRY=0.5; NODE=os.environ.get("NODE_ID","0")
PENDING=None
PUB=None
LOOP=None
def resp(parts):
    out=f"*{len(parts)}\r\n".encode()
    for p in parts:
        b=str(p).encode()
        out+=f"${len(b)}\r\n".encode()+b+b"\r\n"
    return out
def publish():
    if PENDING is not None:
        try:
            if LOOP is not None:
                LOOP.call_soon_threadsafe(PENDING.set)
            else:
                PENDING.set()
        except Exception:
            pass
async def publisher(pending):
    global PUB
    while True:
        await pending.wait()
        pending.clear()
        try:
            if PUB is None:
                PUB=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            reader,writer=PUB
            writer.write(resp(("PUBLISH",CHANNEL,NODE)))
            await writer.drain()
            line=await asyncio.wait_for(reader.readline(),1.0)
            if not line:
                raise ConnectionError("redis closed")
        except Exception:
            if PUB is not None:
                try: PUB[1].close()
                except Exception: pass
            PUB=None
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        writer=None
        try:
            reader,writer=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            writer.write(resp(("SUBSCRIBE",CHANNEL)))
            await writer.drain()
            while True:
                chunk=await reader.read(4096)
                if not chunk:
                    raise ConnectionError("redis closed")
                wake()
        except Exception:
            if writer is not None:
                try: writer.close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,LOOP
    LOOP=asyncio.get_running_loop()
    PENDING=asyncio.Event()
    return asyncio.create_task(publisher(PENDING)),asyncio.create_task(subscriber(wake))

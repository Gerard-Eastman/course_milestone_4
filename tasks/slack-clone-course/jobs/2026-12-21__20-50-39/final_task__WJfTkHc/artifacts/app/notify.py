import asyncio, os
HOST="127.0.0.1"; PORT=6379; CHANNEL="huddle"; RETRY=.5; NODE=os.environ.get("NODE_ID","0")
PENDING=None; CONN=None
def resp(parts):
    return ("*"+str(len(parts))+"\r\n"+"".join("$"+str(len(str(x).encode()))+"\r\n"+str(x)+"\r\n" for x in parts)).encode()
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global CONN
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if CONN is None: CONN=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            CONN[1].write(resp(["PUBLISH",CHANNEL,NODE])); await CONN[1].drain()
            line=await asyncio.wait_for(CONN[0].readline(),1)
            if not line: raise ConnectionError()
        except asyncio.CancelledError: return
        except Exception:
            if CONN:
                try: CONN[1].close()
                except Exception: pass
            CONN=None
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        conn=None
        try:
            conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            conn[1].write(resp(["SUBSCRIBE",CHANNEL])); await conn[1].drain()
            while True:
                data=await conn[0].read(4096)
                if not data: raise ConnectionError()
                wake()
        except asyncio.CancelledError: return
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING
    PENDING=asyncio.Event()
    return asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake))

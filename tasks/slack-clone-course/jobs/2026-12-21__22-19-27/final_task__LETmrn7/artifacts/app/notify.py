import asyncio, os
HOST="127.0.0.1"
PORT=6379
CHANNEL="huddle"
RETRY=0.5
NODE=os.environ.get("NODE_ID","0")
PENDING=None
PUB_TASK=None
SUB_TASK=None
PUB_CONN=None
def resp(parts):
    out="*"+str(len(parts))+"\r\n"
    for p in parts:
        b=str(p).encode()
        out+="$"+str(len(b))+"\r\n"+str(p)+"\r\n"
    return out.encode()
def publish():
    global PENDING
    if PENDING is not None:
        PENDING.set()
async def publisher():
    global PUB_CONN
    while True:
        try:
            await PENDING.wait()
            PENDING.clear()
            try:
                if PUB_CONN is None:
                    PUB_CONN=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
                r,w=PUB_CONN
                w.write(resp(["PUBLISH",CHANNEL,NODE]))
                await w.drain()
                line=await asyncio.wait_for(r.readline(),1.0)
                if not line:
                    w.close()
                    await w.wait_closed()
                    PUB_CONN=None
            except Exception:
                if PUB_CONN is not None:
                    try: PUB_CONN[1].close()
                    except Exception: pass
                PUB_CONN=None
                await asyncio.sleep(RETRY)
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        conn=None
        try:
            conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),0.5)
            r,w=conn
            w.write(resp(["SUBSCRIBE",CHANNEL]))
            await w.drain()
            while True:
                data=await r.read(4096)
                if not data: break
                wake()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if conn:
                try: conn[1].close()
                except Exception: pass
        await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,PUB_TASK,SUB_TASK
    PENDING=asyncio.Event()
    PUB_TASK=asyncio.create_task(publisher())
    SUB_TASK=asyncio.create_task(subscriber(wake))
    return PUB_TASK,SUB_TASK

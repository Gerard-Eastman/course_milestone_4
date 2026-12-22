import asyncio,os
HOST='127.0.0.1'; PORT=6379; CHANNEL='huddle'; RETRY=.5; NODE=os.environ.get('NODE_ID','0')
PENDING=None; PUB=None; WAKE=None; TASKS=[]
def resp(parts):
    return ('*%d\r\n'%len(parts))+''.join('$%d\r\n%s\r\n'%(len(str(x).encode()),x) for x in parts)
def publish():
    if PENDING is not None: PENDING.set()
async def publisher():
    global PUB
    conn=None
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if conn is None: conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            conn[1].write(resp(('PUBLISH',CHANNEL,NODE)).encode()); await conn[1].drain()
            reply=await asyncio.wait_for(conn[0].readline(),1)
            if not reply or not reply.startswith(b':'):
                raise ConnectionError('invalid redis reply')
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            conn=None; await asyncio.sleep(RETRY)
async def subscriber():
    while True:
        conn=None
        try:
            conn=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            conn[1].write(resp(('SUBSCRIBE',CHANNEL)).encode()); await conn[1].drain()
            while True:
                data=await conn[0].read(4096)
                if not data: raise ConnectionError()
                WAKE()
        except Exception:
            if conn:
                try: conn[1].close()
                except Exception: pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING,WAKE,TASKS
    if TASKS and any(not t.done() for t in TASKS): return TASKS
    WAKE=wake; PENDING=asyncio.Event()
    TASKS=[asyncio.create_task(publisher()),asyncio.create_task(subscriber())]
    return TASKS

import asyncio, os
HOST='127.0.0.1'
PORT=6379
CHANNEL='huddle'
RETRY=.5
NODE=os.environ.get('NODE_ID','0')
PENDING=None
PUB=None
def resp(parts):
    return ('*%d\r\n'%len(parts))+''.join('$%d\r\n%s\r\n'%(len(str(x).encode()),x) for x in parts)
def publish():
    if PENDING is not None:
        PENDING.set()
async def publisher():
    global PUB
    conn=None
    while True:
        try:
            await PENDING.wait(); PENDING.clear()
            if conn is None:
                r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
                conn=(r,w); PUB=conn
            r,w=conn;w.write(resp(['PUBLISH',CHANNEL,NODE]).encode());await w.drain()
            reply=await asyncio.wait_for(r.readline(),1)
            if not reply: raise ConnectionError('redis closed')
        except Exception:
            if conn:
                try:conn[1].close()
                except:pass
            conn=None;PUB=None
            await asyncio.sleep(RETRY)
async def subscriber(wake):
    while True:
        w=None
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            w.write(resp(['SUBSCRIBE',CHANNEL]).encode());await w.drain()
            while True:
                data=await r.read(4096)
                if not data:raise ConnectionError()
                wake()
        except Exception:
            if w:
                try:w.close()
                except:pass
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING
    PENDING=asyncio.Event()
    return [asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake))]

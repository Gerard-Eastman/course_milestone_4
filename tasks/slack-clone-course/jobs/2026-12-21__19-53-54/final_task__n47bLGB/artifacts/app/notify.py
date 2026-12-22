import asyncio,os
HOST='127.0.0.1';PORT=6379;CHANNEL='huddle';RETRY=.5;NODE=os.environ.get('NODE_ID','0')
PENDING=None;PCONN=None
def resp(parts):
    return ('*%d\r\n'%len(parts))+''.join('$%d\r\n%s\r\n'%(len(str(x).encode()),x) for x in parts)
def publish():
    if PENDING is not None:PENDING.set()
async def pub():
    global PCONN
    while True:
        try:
            await PENDING.wait();PENDING.clear()
            if PCONN is None: PCONN=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
            PCONN.write(resp(['PUBLISH',CHANNEL,NODE]).encode());await PCONN.drain();line=await asyncio.wait_for(PCONN.readline(),1)
            if not line:raise ConnectionError()
        except Exception:
            if PCONN:
                try:PCONN.close()
                except:pass
            PCONN=None;await asyncio.sleep(RETRY)
async def sub(wake):
    while True:
        r=None
        try:
            r,w=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5);w.write(resp(['SUBSCRIBE',CHANNEL]).encode());await w.drain()
            while True:
                x=await r.read(4096)
                if not x:raise ConnectionError()
                wake()
        except Exception:
            if r: r.close()
            await asyncio.sleep(RETRY)
def start(wake):
    global PENDING
    PENDING=asyncio.Event()
    return asyncio.create_task(pub()),asyncio.create_task(sub(wake))

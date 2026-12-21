import asyncio,os
HOST='127.0.0.1'; PORT=6379; CHANNEL='huddle'; RETRY=.5; NODE=os.getenv('NODE_ID','0')
PENDING=None; PUB=None; SUB=None
def resp(parts):
 return ('*%d\r\n'%len(parts))+''.join('$%d\r\n%s\r\n'%(len(str(x).encode()),x) for x in parts)
def publish():
 if PENDING is not None: PENDING.set()
async def publisher():
 global PUB
 while True:
  await PENDING.wait(); PENDING.clear()
  try:
   if PUB is None: PUB=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5)
   PUB[1].write(resp(('PUBLISH',CHANNEL,NODE)).encode()); await PUB[1].drain(); line=await asyncio.wait_for(PUB[0].readline(),1)
   if not line: raise ConnectionError()
  except Exception:
   if PUB:
    PUB[1].close()
   PUB=None
   await asyncio.sleep(RETRY)
async def subscriber(wake):
 global SUB
 while True:
  try:
   if SUB is None: SUB=await asyncio.wait_for(asyncio.open_connection(HOST,PORT),.5); SUB[1].write(resp(('SUBSCRIBE',CHANNEL)).encode()); await SUB[1].drain()
   b=await SUB[0].read(4096)
   if not b: raise ConnectionError()
   wake()
  except Exception:
   if SUB:
    SUB[1].close()
   SUB=None
   await asyncio.sleep(RETRY)
def start(wake):
 global PENDING
 PENDING=asyncio.Event()
 return asyncio.create_task(publisher()),asyncio.create_task(subscriber(wake))

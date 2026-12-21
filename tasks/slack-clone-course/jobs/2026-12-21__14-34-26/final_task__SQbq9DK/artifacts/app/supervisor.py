import os,sys,signal,subprocess,time,sqlite3
os.makedirs('/app/data',exist_ok=True)
c=sqlite3.connect('/app/data/huddle.db');c.executescript(open('/app/schema.sql').read());c.close()
children=[]
irc=None
redis=None
def launch():
 global irc,redis
 try:
  irc=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
 except Exception: irc=None
 if __import__('shutil').which('redis-server'):
  try: redis=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
  except Exception: redis=None
 for n in range(3):
  f=open(f'/tmp/huddle-node{n}.log','ab')
  children.append(subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(n),'PORT':str(8000+n)},stdout=f,stderr=f))
def stop(*a):
 for p in children+[x for x in (irc,redis) if x is not None]:
  if p.poll() is None:p.terminate()
 sys.exit(0)
signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
open('/app/data/supervisor.pid','w').write(str(os.getpid()));launch()
while True:
 time.sleep(.5)
 if irc is not None and irc.poll() is not None:
  irc=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
 if redis is not None and redis.poll() is not None and __import__('shutil').which('redis-server'):
  redis=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
 for i,p in enumerate(children):
  if p.poll() is not None:
   f=open(f'/tmp/huddle-node{i}.log','ab')
   children[i]=subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(i),'PORT':str(8000+i)},stdout=f,stderr=f)

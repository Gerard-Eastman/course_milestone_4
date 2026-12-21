import os,sys,signal,subprocess,time
os.makedirs('/app/data',exist_ok=True)
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
import sqlite3
c=sqlite3.connect('/app/data/huddle.db'); c.executescript(open('/app/schema.sql').read()); c.close()
children={}
redis_proc=None
def spawn(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    f=open(f'/tmp/huddle-node{n}.log','ab')
    return subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=f,stderr=f)
for n in range(3): children[n]=spawn(n)
try:
    redis_proc=subprocess.Popen(['redis-server','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
except Exception: redis_proc=None
try:
    ircf=open('/tmp/huddle-irc.log','ab'); children['irc']=subprocess.Popen([sys.executable,'/app/irc.py'],env=os.environ.copy(),stdout=ircf,stderr=ircf)
except Exception: pass
def stop(*a):
    for p in children.values():
        if p.poll() is None:p.terminate()
    if redis_proc and redis_proc.poll() is None: redis_proc.terminate()
    sys.exit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for n,p in list(children.items()):
        if p.poll() is not None:
            if n=='irc':
                f=open('/tmp/huddle-irc.log','ab');children[n]=subprocess.Popen([sys.executable,'/app/irc.py'],env=os.environ.copy(),stdout=f,stderr=f)
            else: children[n]=spawn(n)
    if redis_proc is None or redis_proc.poll() is not None:
        try: redis_proc=subprocess.Popen(['redis-server','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
        except Exception: pass
    time.sleep(.5)

import os,sys,time,signal,subprocess,sqlite3
os.makedirs('/app/data',exist_ok=True)
sqlite3.connect('/app/data/huddle.db').executescript(open('/app/schema.sql').read())
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
children={}
redis=None
irc=None
subscribers=[]
try: redis=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
except FileNotFoundError: pass
for _ in range(40):
    if os.system("redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1")==0: break
    time.sleep(.05)
for _ in range(3):
    try: subscribers.append(subprocess.Popen(['redis-cli','-h','127.0.0.1','-p','6379','SUBSCRIBE','huddle'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL))
    except Exception: pass
try: irc=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
except Exception: pass
def start(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    f=open('/tmp/huddle-node%d.log'%n,'ab')
    children[n]=subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=f,stderr=f)
for n in range(3): start(n)
def stop(*x):
    for p in children.values():
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    time.sleep(.5)
    for n,p in list(children.items()):
        if p.poll() is not None: start(n)
    for i,p in enumerate(list(subscribers)):
        if p.poll() is not None:
            try: subscribers[i]=subprocess.Popen(['redis-cli','-h','127.0.0.1','-p','6379','SUBSCRIBE','huddle'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except Exception: pass
    if redis is not None and redis.poll() is not None:
        redis=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)

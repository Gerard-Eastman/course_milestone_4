import os, sys, time, signal, sqlite3, subprocess
from pathlib import Path
BASE="/app"; DATA=BASE+"/data"
os.makedirs(DATA,exist_ok=True)
with open(BASE+"/data/supervisor.pid","w") as f: f.write(str(os.getpid()))
c=sqlite3.connect(DATA+"/huddle.db")
c.executescript(open(BASE+"/schema.sql").read()); c.close()
children={}; extras=[]
def spawn(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    log=open(f"/tmp/huddle-node{n}.log","a")
    return subprocess.Popen([sys.executable,BASE+"/server.py"],env=env,stdout=log,stderr=log)
for n in range(3): children[n]=spawn(n)
try:
    redis=subprocess.Popen(["redis-server","--bind","127.0.0.1","--port","6379","--save",""],stdout=open("/tmp/huddle-redis.log","a"),stderr=subprocess.STDOUT)
    extras.append(redis)
except FileNotFoundError: pass
irc=subprocess.Popen([sys.executable,BASE+"/irc_gateway.py"],stdout=open("/tmp/huddle-irc.log","a"),stderr=subprocess.STDOUT)
extras.append(irc)
def stop(sig=None,frame=None):
    for p in children.values():
        if p.poll() is None: p.terminate()
    for p in extras:
        if p.poll() is None: p.terminate()
    for p in children.values():
        try: p.wait(timeout=3)
        except Exception: p.kill()
    for p in extras:
        try: p.wait(timeout=3)
        except Exception: p.kill()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for n,p in list(children.items()):
        if p.poll() is not None: children[n]=spawn(n)
    if redis.poll() is not None:
        redis=subprocess.Popen(["redis-server","--bind","127.0.0.1","--port","6379","--save",""],stdout=open("/tmp/huddle-redis.log","a"),stderr=subprocess.STDOUT)
        extras[0]=redis
    if irc.poll() is not None:
        irc=subprocess.Popen([sys.executable,BASE+"/irc_gateway.py"],stdout=open("/tmp/huddle-irc.log","a"),stderr=subprocess.STDOUT)
        extras[1]=irc
    time.sleep(.5)

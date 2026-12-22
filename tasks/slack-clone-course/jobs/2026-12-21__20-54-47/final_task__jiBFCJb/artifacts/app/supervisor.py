import os, sys, time, signal, subprocess, sqlite3
os.makedirs("/app/data",exist_ok=True)
open("/app/data/supervisor.pid","w").write(str(os.getpid()))
c=sqlite3.connect("/app/data/huddle.db"); c.executescript(open("/app/schema.sql").read())
redis_proc=None
try:
    redis_proc=subprocess.Popen(["redis-server","--port","6379","--save",""],stdout=open("/tmp/huddle-redis.log","ab"),stderr=subprocess.STDOUT)
except FileNotFoundError:
    pass
c.executescript(open("/app/schema.sql").read())
for stmt in ("ALTER TABLE files ADD COLUMN message_id INTEGER","ALTER TABLE files ADD COLUMN pos INTEGER"):
    try: c.execute(stmt)
    except sqlite3.OperationalError: pass
c.close()
children={}
def spawn(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    f=open(f"/tmp/huddle-node{n}.log","ab")
    return subprocess.Popen([sys.executable,"/app/server.py"],env=env,stdout=f,stderr=f)
for n in range(3): children[n]=spawn(n)
if os.path.exists("/app/irc.py"):
    f=open("/tmp/huddle-irc.log","ab")
    children["irc"]=subprocess.Popen([sys.executable,"/app/irc.py"],env={**os.environ,"HUDDLE_SUPERVISED":"1"},stdout=f,stderr=f)
def stop(*a):
    for p in children.values():
        try: p.terminate()
        except: pass
    sys.exit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    time.sleep(.5)
    for n,p in list(children.items()):
        if p.poll() is not None:
            if n == "irc":
                f=open("/tmp/huddle-irc.log","ab")
                children[n]=subprocess.Popen([sys.executable,"/app/irc.py"],env={**os.environ,"HUDDLE_SUPERVISED":"1"},stdout=f,stderr=f)
            else:
                children[n]=spawn(n)

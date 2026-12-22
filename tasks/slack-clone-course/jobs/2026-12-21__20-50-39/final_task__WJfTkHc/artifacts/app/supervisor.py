import os, sys, time, signal, subprocess, sqlite3
BASE="/app"; children={}; stopping=False
os.makedirs("/app/data",exist_ok=True)
def init_db():
    c=sqlite3.connect("/app/data/huddle.db")
    c.executescript(open("/app/schema.sql").read())
    c.close()
def spawn(n):
    env=os.environ.copy(); env["NODE_ID"]=str(n); env["PORT"]=str(8000+n)
    f=open(f"/tmp/huddle-node{n}.log","ab")
    return subprocess.Popen([sys.executable,"/app/server.py"],env=env,stdout=f,stderr=f)
def start_redis():
    try:
        f=open("/tmp/huddle-redis.log","ab")
        return subprocess.Popen(["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],cwd="/app/data",stdout=f,stderr=f)
    except FileNotFoundError: return None
def stop(sig, frame):
    global stopping
    stopping=True
    for p in list(children.values()):
        if p and p.poll() is None: p.terminate()
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
init_db()
redis=start_redis()
for n in range(3): children[n]=spawn(n)
try:
 f=open("/tmp/huddle-irc.log","ab"); children["irc"]=subprocess.Popen([sys.executable,"/app/irc.py"],stdout=f,stderr=f)
except Exception: pass
open("/app/data/supervisor.pid","w").write(str(os.getpid()))
while not stopping:
    time.sleep(.5)
    for n in range(3):
        p=children.get(n)
        if p is not None and p.poll() is not None: children[n]=spawn(n)
    if "irc" in children and children["irc"].poll() is not None:
        f=open("/tmp/huddle-irc.log","ab")
        env=os.environ.copy(); env["HUDDLE_SUPERVISED"]="1"
        children["irc"]=subprocess.Popen([sys.executable,"/app/irc.py"],env=env,stdout=f,stderr=f)
    if redis is not None and redis.poll() is not None: redis=start_redis()
for p in list(children.values()):
    if p.poll() is None: p.terminate()
if redis and redis.poll() is None: redis.terminate()

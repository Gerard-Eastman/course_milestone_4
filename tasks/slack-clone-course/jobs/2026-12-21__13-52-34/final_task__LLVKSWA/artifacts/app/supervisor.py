import os, signal, sqlite3, subprocess, sys, time
from pathlib import Path
Path("/app/data").mkdir(parents=True,exist_ok=True)
with sqlite3.connect("/app/data/huddle.db") as c:
    c.executescript(Path("/app/schema.sql").read_text())
Path("/app/data/supervisor.pid").write_text(str(os.getpid()))
children={}
def launch_redis():
    f=open("/tmp/huddle-redis.log","a")
    return subprocess.Popen(["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],cwd="/app/data",stdout=f,stderr=f)
def launch(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    f=open(f"/tmp/huddle-node{n}.log","a")
    return subprocess.Popen([sys.executable,"/app/server.py"],env=env,stdout=f,stderr=f)
def launch_irc():
    env=os.environ.copy(); env["HUDDLE_SUPERVISED"]="1"
    f=open("/tmp/huddle-irc.log","a")
    return subprocess.Popen([sys.executable,"/app/irc.py"],env=env,stdout=f,stderr=f)
children["redis"]=launch_redis()
children["irc"]=launch_irc()
for n in range(3): children[n]=launch(n)
def stop(*args):
    for p in children.values():
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for n,p in list(children.items()):
        if p.poll() is not None:
            children[n]=launch_redis() if n=="redis" else (launch_irc() if n=="irc" else launch(n))
    time.sleep(.5)

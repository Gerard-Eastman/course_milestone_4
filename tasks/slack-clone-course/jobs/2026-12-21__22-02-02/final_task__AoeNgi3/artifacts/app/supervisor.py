import os,sys,subprocess,time,signal
os.makedirs("/app/data",exist_ok=True)
import sqlite3
c=sqlite3.connect("/app/data/huddle.db"); c.executescript(open("/app/schema.sql").read()); c.close()
open("/app/data/supervisor.pid","w").write(str(os.getpid()))
children={}
def spawn(name):
    if name=="redis":
        f=open("/tmp/huddle-redis.log","ab")
        return subprocess.Popen(["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],cwd="/app/data",stdout=f,stderr=f)
    if name=="irc":
        f=open("/tmp/huddle-irc.log","ab")
        return subprocess.Popen([sys.executable,"/app/irc.py"],env={**os.environ,"HUDDLE_SUPERVISED":"1"},stdout=f,stderr=f)
    n=int(name[-1]); f=open(f"/tmp/huddle-node{n}.log","ab")
    return subprocess.Popen([sys.executable,"/app/server.py"],env={**os.environ,"NODE_ID":str(n),"PORT":str(8000+n)},stdout=f,stderr=f)
for name in ("redis","node0","node1","node2","irc"): children[name]=spawn(name)
try:
    while True:
        time.sleep(.5)
        for name,p in list(children.items()):
            if p.poll() is not None: children[name]=spawn(name)
except KeyboardInterrupt:
    pass
finally:
    for p in children.values():
        try: p.terminate()
        except Exception: pass

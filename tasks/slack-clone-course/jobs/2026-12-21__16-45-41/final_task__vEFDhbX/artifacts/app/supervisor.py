import os, sys, time, signal, subprocess, sqlite3
BASE="/app"
children={}
def start(name, cmd, env, log):
    f=open(log,"ab")
    children[name]=subprocess.Popen(cmd,env=env,stdout=f,stderr=f)
def launch():
    os.makedirs("/app/data",exist_ok=True)
    c=sqlite3.connect("/app/data/huddle.db")
    c.executescript(open("/app/schema.sql").read()); c.close()
    if subprocess.call(["sh","-c","command -v redis-server >/dev/null 2>&1"])==0:
        start("redis",["redis-server","--port","6379","--save","","--appendonly","no"],os.environ.copy(),"/tmp/huddle-redis.log")
    for n in range(3):
        e=os.environ.copy(); e.update(NODE_ID=str(n),PORT=str(8000+n))
        start("node"+str(n),[sys.executable,"/app/server.py"],e,"/tmp/huddle-node"+str(n)+".log")
    if os.path.exists("/app/irc.py"):
        start("irc",[sys.executable,"/app/irc.py"],os.environ.copy(),"/tmp/huddle-irc.log")
def stop(sig=None,frame=None):
    for p in list(children.values()):
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
open("/app/data/supervisor.pid","w").write(str(os.getpid()))
launch()
while True:
    time.sleep(.5)
    for name,p in list(children.items()):
        if p.poll() is not None:
            if name=="redis" and subprocess.call(["sh","-c","command -v redis-server >/dev/null 2>&1"])!=0: continue
            if name.startswith("node"):
                n=int(name[-1]); e=os.environ.copy(); e.update(NODE_ID=str(n),PORT=str(8000+n))
                start(name,[sys.executable,"/app/server.py"],e,"/tmp/huddle-node"+str(n)+".log")
            elif name=="irc":
                start(name,[sys.executable,"/app/irc.py"],os.environ.copy(),"/tmp/huddle-irc.log")
            else:
                start("redis",["redis-server","--port","6379","--save","","--appendonly","no"],os.environ.copy(),"/tmp/huddle-redis.log")

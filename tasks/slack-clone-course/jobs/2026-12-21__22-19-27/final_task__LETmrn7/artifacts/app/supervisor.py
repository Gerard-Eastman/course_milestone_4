import os, sys, signal, sqlite3, subprocess, time
BASE="/app"
os.makedirs("/app/data",exist_ok=True)
with sqlite3.connect("/app/data/huddle.db") as c:
    c.executescript(open("/app/schema.sql").read())
    cols={r[1] for r in c.execute("PRAGMA table_info(files)")}
    if "message_id" not in cols: c.execute("ALTER TABLE files ADD COLUMN message_id INTEGER")
    if "pos" not in cols: c.execute("ALTER TABLE files ADD COLUMN pos INTEGER")
children={}
def launch(kind, cmd, env, log):
    f=open(log,"ab")
    return subprocess.Popen(cmd,env=env,stdout=f,stderr=f)
def start_all():
    if "redis" not in children:
        children["redis"]=launch("redis",["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],os.environ.copy(),"/tmp/huddle-redis.log")
    for n in range(3):
        env=os.environ.copy(); env.update({"NODE_ID":str(n),"PORT":str(8000+n)})
        children[n]=launch(n,[sys.executable,"/app/server.py"],env,f"/tmp/huddle-node{n}.log")
    if os.path.exists("/app/irc.py"):
        env=os.environ.copy(); env["HUDDLE_SUPERVISED"]="1"
        children["irc"]=launch("irc",[sys.executable,"/app/irc.py"],env,"/tmp/huddle-irc.log")
def stop_all(*_):
    for p in list(children.values()):
        if p.poll() is None:
            p.terminate()
    time.sleep(.2)
    for p in list(children.values()):
        if p.poll() is None:
            p.kill()
    raise SystemExit(0)
open("/app/data/supervisor.pid","w").write(str(os.getpid()))
signal.signal(signal.SIGTERM,stop_all); signal.signal(signal.SIGINT,stop_all)
start_all()
while True:
    time.sleep(.5)
    for key,p in list(children.items()):
        if p.poll() is not None:
            if key=="irc" and not os.path.exists("/app/irc.py"):
                continue
            if key=="redis":
                children[key]=launch(key,["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],os.environ.copy(),"/tmp/huddle-redis.log")
            elif isinstance(key,int):
                env=os.environ.copy(); env.update({"NODE_ID":str(key),"PORT":str(8000+key)})
                children[key]=launch(key,[sys.executable,"/app/server.py"],env,f"/tmp/huddle-node{key}.log")
            else:
                env=os.environ.copy(); env["HUDDLE_SUPERVISED"]="1"
                children[key]=launch(key,[sys.executable,"/app/irc.py"],env,"/tmp/huddle-irc.log")

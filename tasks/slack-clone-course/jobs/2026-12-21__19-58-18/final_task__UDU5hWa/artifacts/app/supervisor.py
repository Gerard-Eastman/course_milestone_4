#!/usr/bin/env python3
import os, signal, subprocess, sys, time
BASE="/app"; children={}; stopping=False; redis_proc=None; irc_proc=None
os.makedirs("/app/data",exist_ok=True)
subprocess.run(["sqlite3", "/app/data/huddle.db"], input=open("/app/schema.sql","rb").read(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) if __import__("shutil").which("sqlite3") else None
if not __import__("os").path.exists("/app/data/huddle.db"):
    import sqlite3
    c=sqlite3.connect("/app/data/huddle.db")
    c.executescript(open("/app/schema.sql").read()); c.commit(); c.close()
with open("/app/data/supervisor.pid","w") as f: f.write(str(os.getpid()))
def start_redis():
    if not __import__("shutil").which("redis-server"): return None
    return subprocess.Popen(["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],cwd="/app/data",stdout=open("/tmp/huddle-redis.log","ab"),stderr=subprocess.STDOUT)
redis_proc=start_redis()
def launch(n):
    env=os.environ.copy(); env["NODE_ID"]=str(n); env["PORT"]=str(8000+n)
    log=open(f"/tmp/huddle-node{n}.log","ab")
    children[n]=subprocess.Popen([sys.executable,"/app/server.py"],env=env,stdout=log,stderr=log)
def stop(sig=None,frame=None):
    global stopping
    stopping=True
    if redis_proc:
        try: redis_proc.terminate()
        except: pass
    if irc_proc:
        try: irc_proc.terminate()
        except: pass
    for p in list(children.values()):
        try: p.terminate()
        except: pass
    for p in list(children.values()):
        try: p.wait(timeout=3)
        except: p.kill()
    raise SystemExit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
for n in range(3): launch(n)
if os.path.exists("/app/irc.py"):
    irc_proc=subprocess.Popen([sys.executable,"/app/irc.py"],stdout=open("/tmp/huddle-irc.log","ab"),stderr=subprocess.STDOUT)
while True:
    time.sleep(.5)
    if stopping: break
    for n,p in list(children.items()):
        if p.poll() is not None: launch(n)
    if irc_proc is not None and irc_proc.poll() is not None:
        irc_proc=subprocess.Popen([sys.executable,"/app/irc.py"],stdout=open("/tmp/huddle-irc.log","ab"),stderr=subprocess.STDOUT)
    if redis_proc is None or redis_proc.poll() is not None:
        redis_proc=start_redis()
    else:
        import socket
        try:
            z=socket.create_connection(("127.0.0.1",6379),0.15); z.close()
        except Exception:
            try: redis_proc.terminate()
            except Exception: pass
            redis_proc=start_redis()

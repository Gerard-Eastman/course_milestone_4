import os, sys, time, signal, subprocess, sqlite3
from pathlib import Path

BASE = "/app"
DATA = BASE + "/data"
children = {}
stopping = False

def start(name, cmd, env, logpath):
    log = open(logpath, "ab")
    p = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)
    children[name] = (p, log, cmd, env, logpath)

def launch(name):
    if name == "redis":
        cmd = ["redis-server", "--port", "6379", "--save", "", "--appendonly", "no", "--bind", "127.0.0.1"]
        env = os.environ.copy()
        start(name, cmd, env, "/tmp/huddle-redis.log")
    elif name.startswith("node"):
        n = int(name[-1])
        env = os.environ.copy()
        env.update({"NODE_ID": str(n), "PORT": str(8000+n), "PYTHONUNBUFFERED": "1"})
        start(name, [sys.executable, BASE+"/server.py"], env, f"/tmp/huddle-node{n}.log")
    elif name == "irc" and os.path.exists(BASE+"/irc.py"):
        start(name, [sys.executable, BASE+"/irc.py"], os.environ.copy(), "/tmp/huddle-irc.log")

def stop(sig=None, frame=None):
    global stopping
    stopping = True
    for p, log, *_ in list(children.values()):
        try: p.terminate()
        except ProcessLookupError: pass
    deadline = time.time()+3
    while time.time()<deadline and children:
        for name,(p,log,*_) in list(children.items()):
            if p.poll() is not None:
                log.close(); children.pop(name,None)
        time.sleep(.05)
    for p,log,*_ in list(children.values()):
        try: p.kill()
        except ProcessLookupError: pass
        log.close()
    raise SystemExit(0)

def main():
    os.makedirs(DATA, exist_ok=True)
    conn = sqlite3.connect(DATA+"/huddle.db")
    conn.executescript(open(BASE+"/schema.sql").read())
    conn.close()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        launch("redis")
    except FileNotFoundError:
        pass
    for n in range(3): launch("node"+str(n))
    if os.path.exists(BASE+"/irc.py"): launch("irc")
    while not stopping:
        time.sleep(.5)
        for name,(p,log,cmd,env,path) in list(children.items()):
            if p.poll() is not None:
                log.close()
                children.pop(name,None)
                time.sleep(.1)
                if name == "redis":
                    try: launch(name)
                    except FileNotFoundError: pass
                else:
                    start(name, cmd, env, path)
if __name__ == "__main__":
    main()

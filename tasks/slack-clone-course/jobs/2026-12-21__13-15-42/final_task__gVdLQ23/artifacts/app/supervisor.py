import os
import signal
import subprocess
import sys
import time

BASE = "/app"
DATA = "/app/data"
children = {}
stopping = False

def launch(name, cmd, env, log_path):
    log = open(log_path, "ab", buffering=0)
    children[name] = (subprocess.Popen(cmd, env=env, stdout=log, stderr=log), log_path, log)

def start_one(name):
    if name == "redis":
        if not __import__("shutil").which("redis-server"):
            return
        launch(name, ["redis-server", "--bind", "127.0.0.1", "--port", "6379",
                      "--save", "", "--appendonly", "no"], os.environ.copy(), "/tmp/huddle-redis.log")
    elif name.startswith("node"):
        n = int(name[-1])
        env = os.environ.copy()
        env.update({"NODE_ID": str(n), "PORT": str(8000 + n)})
        launch(name, [sys.executable, "/app/server.py"], env, f"/tmp/huddle-node{n}.log")
    elif name == "irc" and os.path.exists("/app/irc.py"):
        launch(name, [sys.executable, "/app/irc.py"], os.environ.copy(), "/tmp/huddle-irc.log")

def stop_all(signum=None, frame=None):
    global stopping
    stopping = True
    for proc, _, _ in list(children.values()):
        try:
            proc.terminate()
        except Exception:
            pass

def main():
    global children
    os.makedirs(DATA, exist_ok=True)
    with open("/app/data/supervisor.pid", "w") as f:
        f.write(str(os.getpid()))
    subprocess.run(["sqlite3", f"{DATA}/huddle.db"], stdin=open("/app/schema.sql", "rb"),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False) if __import__("shutil").which("sqlite3") else __import__("sqlite3").connect(f"{DATA}/huddle.db").executescript(open("/app/schema.sql").read())
    signal.signal(signal.SIGTERM, stop_all)
    signal.signal(signal.SIGINT, stop_all)
    for name in ("redis", "node0", "node1", "node2", "irc"):
        start_one(name)
    while not stopping:
        time.sleep(0.5)
        for name, (proc, _, log) in list(children.items()):
            if proc.poll() is not None:
                log.close()
                del children[name]
                if not stopping:
                    start_one(name)
    for proc, _, log in list(children.values()):
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
        log.close()

if __name__ == "__main__":
    main()

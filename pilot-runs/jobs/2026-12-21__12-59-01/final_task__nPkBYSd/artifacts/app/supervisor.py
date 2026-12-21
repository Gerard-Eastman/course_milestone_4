import os, sys, signal, subprocess, time, sqlite3

os.makedirs("/app/data", exist_ok=True)
c = sqlite3.connect("/app/data/huddle.db")
c.executescript(open("/app/schema.sql").read())
cols={r[1] for r in c.execute("PRAGMA table_info(files)").fetchall()}
if "message_id" not in cols:
    c.execute("ALTER TABLE files ADD COLUMN message_id INTEGER")
if "pos" not in cols:
    c.execute("ALTER TABLE files ADD COLUMN pos INTEGER")
c.execute("CREATE TABLE IF NOT EXISTS presence (conn_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, node_id INTEGER NOT NULL)")
gcols={r[1] for r in c.execute("PRAGMA table_info(groups_tbl)").fetchall()}
if "created_at" not in gcols:
    c.execute("ALTER TABLE groups_tbl ADD COLUMN created_at TEXT")
c.commit()
c.close()
open("/app/data/supervisor.pid", "w").write(str(os.getpid()))

procs = []

def spawn_node(i):
    log = open(f"/tmp/huddle-node{i}.log", "a")
    env = {**os.environ, "NODE_ID": str(i), "PORT": str(8000 + i)}
    return subprocess.Popen([sys.executable, "/app/server.py"], env=env, stdout=log, stderr=log), log

def spawn_redis():
    log=open("/tmp/huddle-redis.log","a")
    return subprocess.Popen(["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],cwd="/app/data",stdout=log,stderr=log),log

def spawn_irc():
    log = open("/tmp/huddle-irc.log", "a")
    env = {**os.environ, "HUDDLE_SUPERVISED": "1"}
    return subprocess.Popen([sys.executable, "/app/irc.py"], env=env, stdout=log, stderr=log), log

procs.append(spawn_redis())
for i in range(3):
    procs.append(spawn_node(i))
procs.append(spawn_irc())

def stop(*args):
    for proc, log in procs:
        if proc.poll() is None:
            proc.terminate()
        try:
            log.close()
        except Exception:
            pass
    raise SystemExit

signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)

while True:
    for i, (proc, log) in enumerate(procs):
        if proc.poll() is not None:
            try:
                log.close()
            except Exception:
                pass
            procs[i] = spawn_redis() if i==0 else (spawn_node(i-1) if i<=3 else spawn_irc())
    time.sleep(0.5)

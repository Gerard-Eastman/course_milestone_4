import os, sys, time, signal, subprocess, sqlite3
BASE="/app"; DATA=BASE+"/data"; os.makedirs(DATA,exist_ok=True)
with open(BASE+"/schema.sql") as f: schema=f.read()
c=sqlite3.connect(DATA+"/huddle.db"); c.executescript(schema)
try: c.execute("ALTER TABLE group_members ADD COLUMN pos INTEGER NOT NULL DEFAULT 0")
except sqlite3.OperationalError: pass
c.close()
children={}
def launch(name,cmd,env,log):
    fp=open(log,"ab")
    children[name]=(subprocess.Popen(cmd,env=env,stdout=fp,stderr=fp),fp,cmd,env,log)
def start_all():
    if subprocess.call(["sh","-c","command -v redis-server >/dev/null 2>&1"])==0:
        launch("redis",["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],os.environ.copy(),"/tmp/huddle-redis.log")
    for n in range(3):
        e=os.environ.copy(); e["NODE_ID"]=str(n); e["PORT"]=str(8000+n)
        launch("node"+str(n),[sys.executable,BASE+"/server.py"],e,"/tmp/huddle-node"+str(n)+".log")
    if os.path.exists(BASE+"/irc.py"):
        launch("irc",[sys.executable,BASE+"/irc.py"],os.environ.copy(),"/tmp/huddle-irc.log")
def stop(sig=None,frm=None):
    for p,fp,*_ in children.values():
        try: p.terminate()
        except: pass
    deadline=time.time()+3
    while time.time()<deadline and any(p.poll() is None for p,*_ in children.values()): time.sleep(.1)
    for p,fp,*_ in children.values():
        if p.poll() is None:
            try: p.kill()
            except: pass
        fp.close()
    raise SystemExit(0)
with open(DATA+"/supervisor.pid","w") as f: f.write(str(os.getpid()))
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
start_all()
while True:
    time.sleep(.5)
    for name,(p,fp,cmd,env,log) in list(children.items()):
        if p.poll() is not None:
            fp.close(); launch(name,cmd,env,log)

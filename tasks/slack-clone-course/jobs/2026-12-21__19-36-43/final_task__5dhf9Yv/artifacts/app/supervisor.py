import os,sys,subprocess,signal,time,sqlite3
os.makedirs('/app/data',exist_ok=True)
db=sqlite3.connect('/app/data/huddle.db'); db.executescript(open('/app/schema.sql').read()); db.close()
children=[]
redis_proc=None
def start():
    for n in range(3):
        f=open(f'/tmp/huddle-node{n}.log','ab')
        children.append(subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(n),'PORT':str(8000+n)},stdout=f,stderr=f))
try:
    redis_proc=subprocess.Popen(["redis-server","--port","6379","--bind","127.0.0.1","--save","","--appendonly","no"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
except Exception:
    redis_proc=None
irc=subprocess.Popen([sys.executable,'/app/irc.py'],env={**os.environ,'HUDDLE_SUPERVISED':'1'},stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
start()
try:
    while True:
        time.sleep(.5)
        for i,p in enumerate(children):
            if p.poll() is not None:
                f=open(f'/tmp/huddle-node{i}.log','ab')
                children[i]=subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(i),'PORT':str(8000+i)},stdout=f,stderr=f)
        if irc.poll() is not None:
            irc=subprocess.Popen([sys.executable,'/app/irc.py'],env={**os.environ,'HUDDLE_SUPERVISED':'1'},stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
except KeyboardInterrupt:
    for p in children:
        try: p.terminate()
        except: pass

import os, sys, time, signal, subprocess
os.makedirs('/app/data',exist_ok=True)
import sqlite3
c=sqlite3.connect('/app/data/huddle.db')
if os.path.exists('/app/schema.sql'): c.executescript(open('/app/schema.sql').read())
c.close()
children=[]
def spawn(cmd,env=None,log='/tmp/huddle-child.log',cwd=None):
 f=open(log,'ab'); return subprocess.Popen(cmd,env=env or os.environ.copy(),stdout=f,stderr=f,cwd=cwd)
def start(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    f=open(f'/tmp/huddle-node{n}.log','ab')
    return subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=f,stderr=f)
for n in range(3): children.append(start(n))
redis=spawn(['redis-server','--port','6379','--bind','127.0.0.1','--save','', '--appendonly','no'],log='/tmp/huddle-redis.log',cwd='/app/data')
irc=spawn([sys.executable,'/app/irc.py'],log='/tmp/huddle-irc.log')
children.extend([redis,irc])
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
try:
    while True:
        time.sleep(.5)
        for i,p in enumerate(children):
            if p.poll() is not None:
                children[i]=start(i) if i<3 else (spawn(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],log='/tmp/huddle-redis.log',cwd='/app/data') if i==3 else spawn([sys.executable,'/app/irc.py'],log='/tmp/huddle-irc.log'))
except KeyboardInterrupt: pass
finally:
    for p in children:
        if p.poll() is None: p.terminate()

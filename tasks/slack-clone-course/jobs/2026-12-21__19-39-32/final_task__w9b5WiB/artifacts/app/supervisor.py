import os,sys,time,signal,subprocess
from core import init
init(); ps=[]
redis=None
try:
    redis=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','a'),stderr=subprocess.STDOUT)
except FileNotFoundError:
    redis=None
irc=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','a'),stderr=subprocess.STDOUT)
for n in range(3):
    e=os.environ.copy(); e.update(NODE_ID=str(n),PORT=str(8000+n)); ps.append(subprocess.Popen([sys.executable,'/app/server.py'],env=e,stdout=open('/tmp/huddle-node%d.log'%n,'a'),stderr=subprocess.STDOUT))
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
try:
    while True:
        time.sleep(.5)
        for i,p in enumerate(ps):
            if p.poll() is not None:
                e=os.environ.copy(); e.update(NODE_ID=str(i),PORT=str(8000+i)); ps[i]=subprocess.Popen([sys.executable,'/app/server.py'],env=e,stdout=open('/tmp/huddle-node%d.log'%i,'a'),stderr=subprocess.STDOUT)
        if irc.poll() is not None:
            irc=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','a'),stderr=subprocess.STDOUT)
except KeyboardInterrupt:
    if redis:
        try: redis.terminate()
        except: pass
    try: irc.terminate()
    except: pass
    for p in ps:
        try:p.terminate()
        except:pass

import os,sys,subprocess,signal,time
import core
core.init()
kids=[]
for cmd,log in [([sys.executable,'/app/redis_stub.py'],'/tmp/huddle-redis.log'),([sys.executable,'/app/irc.py'],'/tmp/huddle-irc.log')]:
 kids.append(subprocess.Popen(cmd,stdout=open(log,'a'),stderr=subprocess.STDOUT))
for n in range(3):
 e=os.environ.copy();e.update(NODE_ID=str(n),PORT=str(8000+n))
 kids.append(subprocess.Popen([sys.executable,'/app/server.py'],env=e,stdout=open(f'/tmp/huddle-node{n}.log','a'),stderr=subprocess.STDOUT))
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
try:
 while True:
  for i,p in enumerate(kids):
   if p.poll() is not None:
    if i==0:
     kids[i]=subprocess.Popen([sys.executable,'/app/redis_stub.py'],stdout=open('/tmp/huddle-redis.log','a'),stderr=subprocess.STDOUT)
    elif i==1:
     kids[i]=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','a'),stderr=subprocess.STDOUT)
    else:
     n=i-2; e=os.environ.copy();e.update(NODE_ID=str(n),PORT=str(8000+n));kids[i]=subprocess.Popen([sys.executable,'/app/server.py'],env=e,stdout=open(f'/tmp/huddle-node{n}.log','a'),stderr=subprocess.STDOUT)
  time.sleep(.5)
except KeyboardInterrupt:
 for p in kids:p.terminate()

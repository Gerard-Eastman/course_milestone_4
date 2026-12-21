import os,sys,time,signal,subprocess
os.makedirs('/app/data',exist_ok=True)
subprocess.run(['sqlite3','/app/data/huddle.db'],input=open('/app/schema.sql','rb').read() if os.path.exists('/app/schema.sql') else b'',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
try:
 import sqlite3
 c=sqlite3.connect('/app/data/huddle.db'); c.executescript(open('/app/schema.sql').read()); c.close()
except: pass
ps=[]
if os.path.exists('/app/irc.py'):
 f=open('/tmp/huddle-irc.log','a'); ps.append(('irc',f,subprocess.Popen([sys.executable,'/app/irc.py'],env={**os.environ,'HUDDLE_SUPERVISED':'1'},stdout=f,stderr=f)))
rf=open('/tmp/huddle-redis.log','a'); rp=subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],cwd='/app/data',stdout=rf,stderr=rf)
ps.append(('redis',rf,rp))
for n in range(3):
 f=open(f'/tmp/huddle-node{n}.log','a'); ps.append((n,f,subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(n),'PORT':str(8000+n)},stdout=f,stderr=f)))
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
try:
 while True:
  time.sleep(.5)
  for i,(n,f,p) in enumerate(ps):
   if p.poll() is not None:
    if n=='irc': ps[i]=(n,f,subprocess.Popen([sys.executable,'/app/irc.py'],env={**os.environ,'HUDDLE_SUPERVISED':'1'},stdout=f,stderr=f))
    elif n=='redis': ps[i]=(n,f,subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],cwd='/app/data',stdout=f,stderr=f))
    else: ps[i]=(n,f,subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(n),'PORT':str(8000+int(n))},stdout=f,stderr=f))
except KeyboardInterrupt:
 for n,f,p in ps:p.terminate()

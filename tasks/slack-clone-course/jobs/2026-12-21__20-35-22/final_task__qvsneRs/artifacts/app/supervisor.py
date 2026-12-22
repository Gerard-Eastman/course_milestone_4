import os,sys,signal,subprocess,time
os.makedirs('/app/data',exist_ok=True)
with open('/app/data/supervisor.pid','w') as f:f.write(str(os.getpid()))
import sqlite3
c=sqlite3.connect('/app/data/huddle.db')
c.executescript(open('/app/schema.sql').read()); c.close()
children={}
redis_proc=None
def launch(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    log=open(f'/tmp/huddle-node{n}.log','ab')
    children[n]=subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=log,stderr=log)
for n in range(3): launch(n)
if __import__('shutil').which('redis-server'):
    redis_proc=subprocess.Popen(['redis-server','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
children['irc']=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
try:
    while True:
        time.sleep(.5)
        for n,p in list(children.items()):
            if p.poll() is not None:
                if n=='irc': children[n]=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
                else: launch(n)
        if redis_proc is not None and redis_proc.poll() is not None:
            redis_proc=subprocess.Popen(['redis-server','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
except KeyboardInterrupt: pass
finally:
    for p in children.values():
        try:p.terminate()
        except:pass

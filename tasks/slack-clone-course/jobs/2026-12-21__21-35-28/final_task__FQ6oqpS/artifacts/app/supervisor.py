import os,sys,signal,subprocess,time
os.makedirs('/app/data',exist_ok=True)
subprocess.run(['sqlite3','/app/data/huddle.db'],input=open('/app/schema.sql','rb').read(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) if os.path.exists('/usr/bin/sqlite3') else None
import sqlite3
c=sqlite3.connect('/app/data/huddle.db'); c.executescript(open('/app/schema.sql').read()); c.close()
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
children={}; irc=None
def launch_redis():
    f=open('/tmp/huddle-redis.log','ab')
    return subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','', '--appendonly','no'],cwd='/app/data',stdout=f,stderr=f)
def launch(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    f=open('/tmp/huddle-node%d.log'%n,'ab')
    children[n]=subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=f,stderr=f)
redis=launch_redis()
irc=subprocess.Popen([sys.executable,'/app/irc.py'],env=dict(os.environ,HUDDLE_SUPERVISED='1'),stdout=open('/tmp/huddle-irc.log','ab'),stderr=open('/tmp/huddle-irc.log','ab'))
for n in range(3): launch(n)
try:
    while True:
        time.sleep(.5)
        if redis.poll() is not None: redis=launch_redis()
        if irc.poll() is not None: irc=subprocess.Popen([sys.executable,'/app/irc.py'],env=dict(os.environ,HUDDLE_SUPERVISED='1'),stdout=open('/tmp/huddle-irc.log','ab'),stderr=open('/tmp/huddle-irc.log','ab'))
        for n,p in list(children.items()):
            if p.poll() is not None: launch(n)
except KeyboardInterrupt: pass
finally:
    for p in children.values():
        try: p.terminate()
        except: pass

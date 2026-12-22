import os,sys,signal,subprocess,time
os.makedirs('/app/data',exist_ok=True)
import sqlite3
c=sqlite3.connect('/app/data/huddle.db'); c.executescript(open('/app/schema.sql').read()); c.close()
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
children={}
def spawn(name):
    if name=='redis':
        log=open('/tmp/huddle-redis.log','ab')
        return subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],cwd='/app/data',stdout=log,stderr=log)
    if name=='irc':
        log=open('/tmp/huddle-irc.log','ab')
        env=os.environ.copy(); env['HUDDLE_SUPERVISED']='1'
        return subprocess.Popen([sys.executable,'/app/irc.py'],env=env,stdout=log,stderr=log)
    n=int(name[4:])
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    log=open(f'/tmp/huddle-node{n}.log','ab')
    return subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=log,stderr=log)
for name in ('redis','node0','node1','node2','irc'):
    try: children[name]=spawn(name)
    except FileNotFoundError: pass
def stop(*args):
    for p in children.values():
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for name,p in list(children.items()):
        if p.poll() is not None:
            time.sleep(0.05)
            children[name]=spawn(name)
    time.sleep(.5)

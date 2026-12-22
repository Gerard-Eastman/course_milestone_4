import os,sys,subprocess,signal,time,sqlite3
os.makedirs('/app/data',exist_ok=True)
c=sqlite3.connect('/app/data/huddle.db')
c.executescript(open('/app/schema.sql').read())
c.close()
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
children={}
handles={}
def spawn(name):
    if name.startswith('node'):
        n=int(name[4:]); env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
        log='/tmp/huddle-node%d.log'%n
        p=subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=open(log,'ab'),stderr=subprocess.STDOUT)
    elif name=='redis':
        p=subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],cwd='/app/data',stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
    elif name=='irc':
        env=os.environ.copy()
        p=subprocess.Popen([sys.executable,'/app/irc.py'],env=env,stdout=open('/tmp/huddle-irc.log','ab'),stderr=subprocess.STDOUT)
    else:
        return
    children[name]=p
names=['node0','node1','node2','redis']
if os.path.exists('/app/irc.py'): names.append('irc')
for name in names: spawn(name)
try:
    while True:
        time.sleep(.5)
        now=time.monotonic()
        for name in names:
            p=children.get(name)
            if p is not None and p.poll() is not None:
                last=handles.get(name,0)
                if now-last>=1:
                    handles[name]=now
                    spawn(name)
except (KeyboardInterrupt,SystemExit):
    for p in list(children.values()):
        if p.poll() is None: p.terminate()
    for p in list(children.values()):
        try: p.wait(2)
        except Exception: pass

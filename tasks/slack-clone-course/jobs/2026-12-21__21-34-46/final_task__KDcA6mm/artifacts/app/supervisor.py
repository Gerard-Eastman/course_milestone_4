import os, sys, time, signal, subprocess
os.makedirs('/app/data', exist_ok=True)
with open('/app/data/supervisor.pid','w') as f:
    f.write(str(os.getpid()))
procs={}
logs={}
def spawn(name):
    if name.startswith('node'):
        n=int(name[4:])
        env=os.environ.copy()
        env.update(NODE_ID=str(n),PORT=str(8000+n))
        log=open('/tmp/huddle-node%d.log'%n,'a')
        logs[name]=log
        procs[name]=subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=log,stderr=log)
    elif name=='redis':
        if not os.path.exists('/usr/bin/redis-server') and not os.path.exists('/bin/redis-server'):
            return
        log=open('/tmp/huddle-redis.log','a')
        logs[name]=log
        procs[name]=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save','', '--appendonly','no'],stdout=log,stderr=log)
    elif name=='irc' and os.path.exists('/app/irc.py'):
        log=open('/tmp/huddle-irc.log','a')
        logs[name]=log
        procs[name]=subprocess.Popen([sys.executable,'/app/irc.py'],env=dict(os.environ,HUDDLE_SUPERVISED='1'),stdout=log,stderr=log)
def stop(signum=None,frame=None):
    for p in list(procs.values()):
        if p.poll() is None:
            try: p.terminate()
            except Exception: pass
    raise SystemExit(0)
signal.signal(signal.SIGTERM,stop)
signal.signal(signal.SIGINT,stop)
names=['redis','node0','node1','node2']
if os.path.exists('/app/irc.py'):
    names.append('irc')
for name in names:
    spawn(name)
try:
    while True:
        time.sleep(0.5)
        for name in names:
            p=procs.get(name)
            if p is None or p.poll() is not None:
                spawn(name)
finally:
    stop()

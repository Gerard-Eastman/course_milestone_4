import os, sys, signal, subprocess, time, sqlite3
BASE='/app'
os.makedirs('/app/data',exist_ok=True)
with open('/app/schema.sql') as f: schema=f.read()
c=sqlite3.connect('/app/data/huddle.db')
c.executescript(schema); c.close()
with open('/app/data/supervisor.pid','w') as f: f.write(str(os.getpid()))
children={}
def launch(kind):
    if kind=='redis':
        cmd=['redis-server','--port','6379','--save','', '--appendonly','no','--bind','127.0.0.1']
        log='/tmp/huddle-redis.log'; env=os.environ.copy()
    elif kind=='irc':
        cmd=[sys.executable,'/app/irc.py']; log='/tmp/huddle-irc.log'; env=os.environ.copy()
    else:
        n=int(kind); cmd=[sys.executable,'/app/server.py']; log=f'/tmp/huddle-node{n}.log'; env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    try:
        out=open(log,'ab')
        p=subprocess.Popen(cmd,env=env,stdout=out,stderr=out)
        children[kind]=(p,out)
    except FileNotFoundError:
        if kind=='redis': pass
def stop(sig=None,frame=None):
    for p,o in list(children.values()):
        try:p.terminate()
        except:pass
    for p,o in list(children.values()):
        try:p.wait(timeout=3)
        except:pass
        o.close()
    sys.exit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
launch('redis')
for n in range(3): launch(str(n))
if os.path.exists('/app/irc.py'): launch('irc')
while True:
    time.sleep(.5)
    for k,(p,o) in list(children.items()):
        if p.poll() is not None:
            o.close(); del children[k]; launch(k)

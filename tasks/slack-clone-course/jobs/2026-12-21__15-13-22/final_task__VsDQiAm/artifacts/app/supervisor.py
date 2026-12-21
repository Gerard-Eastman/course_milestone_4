import os,sys,signal,subprocess,time,sqlite3
os.makedirs('/app/data',exist_ok=True)
c=sqlite3.connect('/app/data/huddle.db'); c.executescript(open('/app/schema.sql').read()); c.close()
children=[]
gateway=None
def launch():
    global children,gateway
    gateway=subprocess.Popen([sys.executable,'/app/gateways.py'],stdout=open('/tmp/huddle-gateway.log','ab'),stderr=subprocess.STDOUT)
    for n in range(3):
        f=open(f'/tmp/huddle-node{n}.log','ab')
        children.append(subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(n),'PORT':str(8000+n)},stdout=f,stderr=f))
def stop(*a):
    for p in children:
        if p.poll() is None:p.terminate()
    if gateway and gateway.poll() is None: gateway.terminate()
    sys.exit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
launch()
while True:
    time.sleep(.5)
    for i,p in enumerate(children):
        if p.poll() is not None:
            f=open(f'/tmp/huddle-node{i}.log','ab')
            children[i]=subprocess.Popen([sys.executable,'/app/server.py'],env={**os.environ,'NODE_ID':str(i),'PORT':str(8000+i)},stdout=f,stderr=f)

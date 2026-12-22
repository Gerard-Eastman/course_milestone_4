import os,sys,subprocess,signal,time
os.makedirs('/app/data',exist_ok=True)
subprocess.run(['sqlite3','/app/data/huddle.db','.read /app/schema.sql'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
children=[]
redis=None
try:
    redis=subprocess.Popen(['redis-server','--port','6379','--save',''],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
except Exception: pass
for n in range(3):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    children.append(subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=open(f'/tmp/huddle-node{n}.log','w'),stderr=subprocess.STDOUT))
children.append(subprocess.Popen([sys.executable,'/app/irc.py'],env=os.environ.copy(),stdout=open('/tmp/huddle-irc.log','w'),stderr=subprocess.STDOUT))
def stop(*x):
    for p in children:
        if p.poll() is None: p.terminate()
    sys.exit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for i,p in enumerate(children):
        if p.poll() is not None:
            if i < 3:
                env=os.environ.copy(); env.update(NODE_ID=str(i),PORT=str(8000+i))
                children[i]=subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=open(f'/tmp/huddle-node{i}.log','a'),stderr=subprocess.STDOUT)
            else:
                children[i]=subprocess.Popen([sys.executable,'/app/irc.py'],env=os.environ.copy(),stdout=open('/tmp/huddle-irc.log','a'),stderr=subprocess.STDOUT)
    time.sleep(.5)

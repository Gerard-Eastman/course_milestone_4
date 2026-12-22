#!/usr/bin/env python3
import os,sys,subprocess,time,signal
os.makedirs('/app/data',exist_ok=True)
subprocess.run(['sqlite3','/app/data/huddle.db','.read /app/schema.sql'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
children={}
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
def start(n):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    f=open('/tmp/huddle-node%d.log'%n,'a')
    return subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=f,stderr=f)
def start_redis():
    f=open('/tmp/huddle-redis.log','a')
    return subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],cwd='/app/data',stdout=f,stderr=f)
def start_irc():
    f=open('/tmp/huddle-irc.log','a')
    env=os.environ.copy(); env['HUDDLE_SUPERVISED']='1'
    return subprocess.Popen([sys.executable,'/app/irc.py'],env=env,stdout=f,stderr=f)
children['redis']=start_redis()
children['irc']=start_irc()
for n in range(3): children[n]=start(n)
def stop(*a):
    for p in children.values(): p.terminate()
    sys.exit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for n in range(3):
        p=children.get(n)
        if p is None or p.poll() is not None:
            children[n]=start(n)
    p=children.get('redis')
    if p is None or p.poll() is not None:
        children['redis']=start_redis()
    p=children.get('irc')
    if p is None or p.poll() is not None:
        children['irc']=start_irc()
    time.sleep(.5)

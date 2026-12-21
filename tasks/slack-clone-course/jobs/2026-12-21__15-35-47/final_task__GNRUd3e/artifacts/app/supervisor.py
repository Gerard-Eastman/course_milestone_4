import os,sys,time,signal,subprocess,shutil
os.makedirs('/app/data',exist_ok=True)
try:
    subprocess.run(['sqlite3','/app/data/huddle.db'],input=open('/app/schema.sql','rb').read(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
except FileNotFoundError:
    import sqlite3
    c=sqlite3.connect('/app/data/huddle.db')
    c.executescript(open('/app/schema.sql').read()); c.close()
kids=[]
def start_irc():
    e=os.environ.copy(); e['HUDDLE_SUPERVISED']='1'
    return subprocess.Popen([sys.executable,'/app/irc.py'],env=e,stdout=open('/tmp/huddle-irc.log','a'),stderr=subprocess.STDOUT)
irc=start_irc()
def start_node(n):
    e=os.environ.copy(); e.update(NODE_ID=str(n),PORT=str(8000+n))
    return subprocess.Popen([sys.executable,'/app/server.py'],env=e,stdout=open(f'/tmp/huddle-node{n}.log','a'),stderr=subprocess.STDOUT)
def start_redis():
    exe=shutil.which('redis-server')
    if not exe: return None
    return subprocess.Popen([exe,'--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],stdout=open('/tmp/huddle-redis.log','a'),stderr=subprocess.STDOUT)
redis=start_redis()
for n in range(3): kids.append(start_node(n))
try:
    while True:
        time.sleep(.5)
        if redis is not None and redis.poll() is not None: redis=start_redis()
        if irc.poll() is not None: irc=start_irc()
        for i,p in enumerate(kids):
            if p.poll() is not None: kids[i]=start_node(i)
except KeyboardInterrupt:
    if redis is not None: redis.terminate()
    irc.terminate()
    for p in kids: p.terminate()

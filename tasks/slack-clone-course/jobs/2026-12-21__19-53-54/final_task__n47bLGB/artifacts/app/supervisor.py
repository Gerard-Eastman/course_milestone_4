import os,sys,subprocess,time,sqlite3,shutil
os.makedirs('/app/data',exist_ok=True)
with sqlite3.connect('/app/data/huddle.db') as c:c.executescript(open('/app/schema.sql').read())
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
children={}
def start(k,cmd,env=None,log='/tmp/huddle.log'):
    f=open(log,'a');children[k]=subprocess.Popen(cmd,env=env or os.environ.copy(),stdout=f,stderr=f,cwd='/app/data' if k=='redis' else None)
def node(n):
    e=os.environ.copy();e.update(NODE_ID=str(n),PORT=str(8000+n))
    start(n,[sys.executable,'/app/server.py'],e,'/tmp/huddle-node%d.log'%n)
for n in range(3):node(n)
if os.path.exists('/app/irc.py'): start('irc',[sys.executable,'/app/irc.py'],log='/tmp/huddle-irc.log')
if shutil.which('redis-server'):start('redis',['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],log='/tmp/huddle-redis.log')
try:
    while True:
        time.sleep(.5)
        for k,p in list(children.items()):
            if p.poll() is not None:
                if k=='irc':start(k,[sys.executable,'/app/irc.py'],log='/tmp/huddle-irc.log')
                elif k=='redis':start(k,['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],log='/tmp/huddle-redis.log')
                else:node(k)
except KeyboardInterrupt:pass
finally:
    for p in children.values():
        try:p.terminate()
        except:pass

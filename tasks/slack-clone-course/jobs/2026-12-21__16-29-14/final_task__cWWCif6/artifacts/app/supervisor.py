import os, sys, time, signal, subprocess
DATA='/app/data'
os.makedirs(DATA,exist_ok=True)
open(DATA+'/supervisor.pid','w').write(str(os.getpid()))
subprocess.run(['sqlite3',DATA+'/huddle.db','.read /app/schema.sql'],check=False) if __import__('shutil').which('sqlite3') else None
if not __import__('os').path.exists(DATA+'/huddle.db'):
    import sqlite3
    c=sqlite3.connect(DATA+'/huddle.db'); c.executescript(open('/app/schema.sql').read()); c.close()
children={}
def spawn(name,cmd,env,log):
    f=open(log,'ab')
    children[name]=[subprocess.Popen(cmd,env=env,stdout=f,stderr=f),f,cmd,env,log]
for n in range(3):
    env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
    spawn('node'+str(n),[sys.executable,'/app/server.py'],env,'/tmp/huddle-node'+str(n)+'.log')
if __import__('shutil').which('redis-server'):
    spawn('redis',[__import__('shutil').which('redis-server'),'--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],os.environ.copy(),'/tmp/huddle-redis.log')
if os.path.exists('/app/irc.py'):
    spawn('irc',[sys.executable,'/app/irc.py'],os.environ.copy(),'/tmp/huddle-irc.log')
stopping=False
def stop(*args):
    global stopping
    stopping=True
    for p in children.values():
        try: p[0].terminate()
        except Exception: pass
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while not stopping:
    time.sleep(.5)
    for name,p in list(children.items()):
        if p[0].poll() is not None:
            try: p[1].close()
            except Exception: pass
            if name.startswith('node'):
                n=name[-1]; env=os.environ.copy(); env.update(NODE_ID=n,PORT=str(8000+int(n)))
                spawn(name,[sys.executable,'/app/server.py'],env,'/tmp/huddle-node'+n+'.log')
            elif name=='redis' and __import__('shutil').which('redis-server'):
                spawn(name,[__import__('shutil').which('redis-server'),'--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],os.environ.copy(),'/tmp/huddle-redis.log')
            elif name=='irc' and os.path.exists('/app/irc.py'):
                spawn(name,[sys.executable,'/app/irc.py'],os.environ.copy(),'/tmp/huddle-irc.log')
for p in children.values():
    try: p[0].wait(timeout=3)
    except Exception: pass

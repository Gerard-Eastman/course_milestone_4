import os, sys, time, signal, subprocess
from pathlib import Path
BASE='/app'; DATA=BASE+'/data'
Path(DATA).mkdir(parents=True,exist_ok=True)
with open(DATA+'/supervisor.pid','w') as f:f.write(str(os.getpid()))
subprocess.run(['sqlite3',DATA+'/huddle.db','.read '+BASE+'/schema.sql'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) if __import__('shutil').which('sqlite3') else __import__('sqlite3').connect(DATA+'/huddle.db').executescript(open(BASE+'/schema.sql').read())
children={}
def launch(name,cmd,env=None,log=None):
    out=open(log,'ab') if log else subprocess.DEVNULL
    children[name]=subprocess.Popen(cmd,env=env or os.environ.copy(),stdout=out,stderr=out)
def stop_all(*args):
    for p in list(children.values()):
        if p.poll() is None:p.terminate()
    time.sleep(.5)
    for p in list(children.values()):
        if p.poll() is None:p.kill()
    raise SystemExit(0)
signal.signal(signal.SIGTERM,stop_all);signal.signal(signal.SIGINT,stop_all)
if __import__('shutil').which('redis-server'):
    launch('redis',['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],log='/tmp/huddle-redis.log')
for n in range(3):
    e=os.environ.copy();e.update(NODE_ID=str(n),PORT=str(8000+n))
    launch('node'+str(n),[sys.executable,BASE+'/server.py'],e,'/tmp/huddle-node'+str(n)+'.log')
if os.path.exists(BASE+'/irc.py'): launch('irc',[sys.executable,BASE+'/irc.py'],{**os.environ,'HUDDLE_SUPERVISED':'1'},'/tmp/huddle-irc.log')
while True:
    time.sleep(.5)
    for name,p in list(children.items()):
        if p.poll() is not None:
            if name=='redis' and not __import__('shutil').which('redis-server'):continue
            if name.startswith('node'):
                n=name[-1];e=os.environ.copy();e.update(NODE_ID=n,PORT=str(8000+int(n)))
                launch(name,[sys.executable,BASE+'/server.py'],e,'/tmp/huddle-node'+n+'.log')
            elif name=='irc' and os.path.exists(BASE+'/irc.py'):launch(name,[sys.executable,BASE+'/irc.py'],{**os.environ,'HUDDLE_SUPERVISED':'1'},'/tmp/huddle-irc.log')
            elif name=='redis':launch(name,['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],log='/tmp/huddle-redis.log')

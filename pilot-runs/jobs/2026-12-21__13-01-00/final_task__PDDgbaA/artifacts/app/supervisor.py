import os, sys, signal, time, subprocess
from pathlib import Path
BASE='/app'
DATA=BASE+'/data'
Path(DATA).mkdir(parents=True,exist_ok=True)
with open(DATA+'/supervisor.pid','w') as f: f.write(str(os.getpid()))
import sqlite3
conn=sqlite3.connect(DATA+'/huddle.db')
conn.executescript(open(BASE+'/schema.sql').read())
conn.close()
children={}
def start(name,cmd,env=None,log=None):
    out=open(log,'a') if log else subprocess.DEVNULL
    p=subprocess.Popen(cmd,env=env or os.environ.copy(),stdout=out,stderr=out)
    children[name]=(p, out)
def launch(name):
    if name=='redis':
        start(name,['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],log='/tmp/huddle-redis.log')
    elif name.startswith('node'):
        n=int(name[-1]); env=os.environ.copy(); env.update({'NODE_ID':str(n),'PORT':str(8000+n)})
        start(name,[sys.executable,BASE+'/server.py'],env,'/tmp/huddle-node%d.log'%n)
    elif name=='irc' and os.path.exists(BASE+'/irc.py'):
        env=os.environ.copy(); env['HUDDLE_SUPERVISED']='1'; start(name,[sys.executable,BASE+'/irc.py'],env=env,log='/tmp/huddle-irc.log')
for name in ('redis','node0','node1','node2','irc'):
    if name=='redis' and not any(Path('/usr/bin/'+x).exists() for x in ('redis-server',)): continue
    if name=='irc' and not os.path.exists(BASE+'/irc.py'): continue
    launch(name)
def stop(sig,frame):
    for p,o in children.values():
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    for name,(p,o) in list(children.items()):
        if p.poll() is not None:
            o.close()
            launch(name)
    time.sleep(.5)

#!/usr/bin/env python3
import os, sys, signal, subprocess, time
BASE='/app'; os.makedirs('/app/data',exist_ok=True)
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
subprocess.run(['python3','-c',"import sqlite3; c=sqlite3.connect('/app/data/huddle.db'); c.executescript(open('/app/schema.sql').read()); c.close()"],check=True)
children={}
def spawn(key,cmd,env,log):
    f=open(log,'a')
    children[key]=subprocess.Popen(cmd,env=env,stdout=f,stderr=f)
def launch():
    if 'redis' not in children or children['redis'].poll() is not None:
        try: spawn('redis',['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],dict(os.environ),'/tmp/huddle-redis.log')
        except FileNotFoundError: pass
    for n in range(3):
        k='node'+str(n)
        if k not in children or children[k].poll() is not None:
            e=os.environ.copy(); e.update(NODE_ID=str(n),PORT=str(8000+n))
            spawn(k,[sys.executable,'/app/server.py'],e,'/tmp/huddle-'+k+'.log')
    if os.path.exists('/app/irc.py') and ('irc' not in children or children['irc'].poll() is not None):
        e=os.environ.copy(); e['HUDDLE_SUPERVISED']='1'
        spawn('irc',[sys.executable,'/app/irc.py'],e,'/tmp/huddle-irc.log')
def stop(sig=None,frame=None):
    for p in children.values():
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
while True:
    launch(); time.sleep(.5)

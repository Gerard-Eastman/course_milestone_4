#!/usr/bin/env python3
import os, signal, subprocess, sys, time
BASE='/app'
DATA='/app/data'
os.makedirs(DATA,exist_ok=True)
open(DATA+'/supervisor.pid','w').write(str(os.getpid()))
subprocess.run(['sqlite3',DATA+'/huddle.db'],input=open(BASE+'/schema.sql','rb').read(),check=False)
children={}
def start(name,cmd,env,log,cwd=None):
    f=open(log,'ab')
    children[name]=subprocess.Popen(cmd,env=env,stdout=f,stderr=f,cwd=cwd)
def launch():
    if 'redis' not in children or children['redis'].poll() is not None:
        start('redis',['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],os.environ.copy(),'/tmp/huddle-redis.log','/app/data')
    for n in range(3):
        name='node'+str(n)
        if name not in children or children[name].poll() is not None:
            env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
            start(name,[sys.executable,BASE+'/server.py'],env,'/tmp/huddle-'+name+'.log')
    if os.path.exists(BASE+'/irc.py') and ('irc' not in children or children['irc'].poll() is not None):
        env=os.environ.copy(); env['HUDDLE_SUPERVISED']='1'
        start('irc',[sys.executable,BASE+'/irc.py'],env,'/tmp/huddle-irc.log')
def stop(*args):
    for p in children.values():
        if p.poll() is None: p.terminate()
    raise SystemExit
signal.signal(signal.SIGTERM,stop)
signal.signal(signal.SIGINT,stop)
while True:
    launch()
    time.sleep(.5)

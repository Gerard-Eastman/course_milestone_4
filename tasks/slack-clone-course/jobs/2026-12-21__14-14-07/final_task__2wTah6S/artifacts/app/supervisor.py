import os,sys,signal,subprocess,time
os.makedirs('/app/data',exist_ok=True)
subprocess.run(['sqlite3','/app/data/huddle.db'],input=open('/app/schema.sql','rb').read(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) if __import__('shutil').which('sqlite3') else None
if not __import__('sqlite3').connect('/app/data/huddle.db').execute('select 1'): pass
# apply schema through Python sqlite so sqlite3 CLI is not required
c=__import__('sqlite3').connect('/app/data/huddle.db')
c.executescript(open('/app/schema.sql').read()); c.close()
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
children={}
redis=None
try:
 redis=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
except: pass
def start(n):
 env=os.environ.copy();env.update(NODE_ID=str(n),PORT=str(8000+n))
 f=open('/tmp/huddle-node%d.log'%n,'ab')
 return subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=f,stderr=f)
for n in range(3): children[n]=start(n)
f=open('/tmp/huddle-irc.log','ab'); children['irc']=subprocess.Popen([sys.executable,'/app/irc.py'],stdout=f,stderr=f)
def stop(*a):
 for p in list(children.values())+([redis] if redis else []):
  if p and p.poll() is None:p.terminate()
 for p in children.values():
  try:p.wait(3)
  except: p.kill()
 sys.exit(0)
signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
while True:
 for n,p in list(children.items()):
  if p.poll() is not None: children[n]=start(n) if isinstance(n,int) else subprocess.Popen([sys.executable,'/app/irc.py'],stdout=open('/tmp/huddle-irc.log','ab'),stderr=open('/tmp/huddle-irc.log','ab'))
 if redis and redis.poll() is not None:
  redis=subprocess.Popen(['redis-server','--bind','127.0.0.1','--port','6379','--save',''],stdout=open('/tmp/huddle-redis.log','ab'),stderr=subprocess.STDOUT)
 time.sleep(.5)

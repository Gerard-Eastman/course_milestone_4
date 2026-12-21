import os,sys,signal,subprocess,time,sqlite3
os.makedirs('/app/data',exist_ok=True)
sqlite3.connect('/app/data/huddle.db').executescript(open('/app/schema.sql').read())
open('/app/data/supervisor.pid','w').write(str(os.getpid()))
children={}
def launch(kind):
 if kind=='redis':
  cmd=['redis-server','--port','6379','--save','""','--appendonly','no']
  out=open('/tmp/huddle-redis.log','a')
  try: return subprocess.Popen(cmd,stdout=out,stderr=out)
  except FileNotFoundError: return None
 if kind=='irc' and not os.path.exists('/app/irc.py'): return None
 if kind=='irc':
  out=open('/tmp/huddle-irc.log','a'); return subprocess.Popen([sys.executable,'/app/irc.py'],stdout=out,stderr=out)
 n=int(kind); out=open(f'/tmp/huddle-node{n}.log','a')
 env=os.environ.copy(); env.update(NODE_ID=str(n),PORT=str(8000+n))
 return subprocess.Popen([sys.executable,'/app/server.py'],env=env,stdout=out,stderr=out)
def stop(sig=None,frame=None):
 for p in children.values():
  if p and p.poll() is None: p.terminate()
 raise SystemExit(0)
signal.signal(signal.SIGTERM,stop); signal.signal(signal.SIGINT,stop)
for k in ['redis',0,1,2,'irc']:
 p=launch(k)
 if p: children[k]=p
while True:
 for k,p in list(children.items()):
  if p.poll() is not None:
   q=launch(k)
   if q: children[k]=q
 time.sleep(.5)

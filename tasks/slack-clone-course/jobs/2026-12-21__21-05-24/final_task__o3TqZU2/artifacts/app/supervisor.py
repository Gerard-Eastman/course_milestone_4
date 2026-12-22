import subprocess,os,time,sqlite3,socket
os.makedirs('/app/data',exist_ok=True)
c=sqlite3.connect('/app/data/huddle.db');c.executescript(open('/app/schema.sql').read());c.close()
irc=subprocess.Popen(['python3','/app/irc.py'],stdout=open('/tmp/huddle-irc.log','a'),stderr=subprocess.STDOUT)
redis=None
def redis_up():
 s=socket.socket();s.settimeout(.2)
 try:s.connect(('127.0.0.1',6379));s.close();return True
 except:s.close();return False
if not redis_up():
 try: redis=subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],stdout=open('/tmp/huddle-redis.log','a'),stderr=subprocess.STDOUT)
 except FileNotFoundError: pass
ps=[]
def launch(i):
 e=os.environ.copy();e.update(NODE_ID=str(i),PORT=str(8000+i))
 return subprocess.Popen(['python3','/app/server.py'],env=e,stdout=open(f'/tmp/huddle-node{i}.log','a'),stderr=subprocess.STDOUT)
for i in range(3):ps.append(launch(i))
try:
 while True:
  time.sleep(.5)
  for i,p in enumerate(ps):
   if p.poll() is not None:ps[i]=launch(i)
  if irc is not None and irc.poll() is not None:
   irc=subprocess.Popen(['python3','/app/irc.py'],stdout=open('/tmp/huddle-irc.log','a'),stderr=subprocess.STDOUT)
  if redis is not None and redis.poll() is not None and not redis_up():
   redis=subprocess.Popen(['redis-server','--port','6379','--bind','127.0.0.1','--save','','--appendonly','no'],stdout=open('/tmp/huddle-redis.log','a'),stderr=subprocess.STDOUT)
except KeyboardInterrupt:
 for p in ps:
  try:p.terminate()
  except:pass

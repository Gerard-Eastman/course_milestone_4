#!/bin/sh
mkdir -p /app/data
if command -v redis-server >/dev/null 2>&1; then
  redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --save "" --appendonly no >/tmp/huddle-redis.log 2>&1 || true
  (
    while :; do
      if ! redis-cli -h 127.0.0.1 -p 6379 ping 2>/dev/null | grep -q PONG; then
        redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --save "" --appendonly no >/tmp/huddle-redis.log 2>&1 || true
      fi
      sleep 1
    done
  ) &
fi
run_node() {
  port="$1"; node="$2"
  while :; do
    PORT="$port" NODE_ID="$node" python3 /app/server.py >/tmp/huddle-node-"$node".log 2>&1
    sleep 0.2
  done
}
run_irc() {
  while :; do
    python3 -c 'import sys;sys.path.insert(0,"/app");from server import IRC,ThreadingTCPServer;ThreadingTCPServer(("0.0.0.0",6667),IRC).serve_forever()' >/tmp/huddle-irc.log 2>&1
    sleep 0.2
  done
}
run_node 8000 0 &
run_node 8001 1 &
run_node 8002 2 &
run_irc &
wait

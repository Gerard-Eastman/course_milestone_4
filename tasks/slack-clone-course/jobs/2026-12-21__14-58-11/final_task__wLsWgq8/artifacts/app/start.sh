#!/bin/sh
mkdir -p /app/data
if command -v redis-server >/dev/null 2>&1; then
  redis-server --daemonize yes --bind 127.0.0.1 --port 6379 >/tmp/huddle-redis.log 2>&1 || true
fi
run_node() {
  id="$1"; port="$2"
  while :; do
    NODE_ID="$id" PORT="$port" python3 -u /app/app.py &
    p=$!
    wait "$p"
    sleep 1
  done
}
run_node 0 8000 & P0=$!
run_node 1 8001 & P1=$!
run_node 2 8002 & P2=$!
trap 'kill "$P0" "$P1" "$P2" 2>/dev/null; exit 0' TERM INT EXIT
while :; do
  if command -v redis-cli >/dev/null 2>&1 && ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
    redis-server --daemonize yes --bind 127.0.0.1 --port 6379 >/tmp/huddle-redis.log 2>&1 || true
  fi
  sleep 1
done

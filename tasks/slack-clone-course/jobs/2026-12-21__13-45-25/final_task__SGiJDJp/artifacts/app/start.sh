#!/bin/sh
set -eu
mkdir -p /app
if ! ss -ltn '( sport = :6379 )' | grep -q LISTEN; then redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no >/app/redis.log 2>&1 & echo $! > /app/redis.pid; else echo 0 > /app/redis.pid; fi
for i in 0 1 2; do PORT=$((8000+i)) NODE_ID=$i python3 /app/app.py > /app/node$i.log 2>&1 & echo $! > /app/node$i.pid; done
PORT=6667 python3 /app/app.py > /app/irc.log 2>&1 & echo $! > /app/irc.pid
cleanup(){ for f in /app/node0.pid /app/node1.pid /app/node2.pid /app/irc.pid /app/redis.pid; do [ -s "$f" ] || continue; n=$(cat "$f"); case "$n" in ''|0) ;; *) kill "$n" 2>/dev/null || true ;; esac; done; }; trap cleanup INT TERM EXIT
wait

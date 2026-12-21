#!/bin/sh
mkdir -p /app
for i in 0 1 2; do PORT=$((8000+i)) NODE_ID=$i python3 /app/app.py & echo $! > /app/node$i.pid; done
wait

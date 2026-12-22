#!/bin/sh
cd /app
mkdir -p /app/data
python3 -c 'import aiohttp' >/dev/null 2>&1 || pip install -q -r /app/requirements.txt
exec python3 /app/supervisor.py

#!/bin/sh
[ -f /app/requirements.txt ] && python3 -c 'import aiohttp' >/dev/null 2>&1 || pip install -q -r /app/requirements.txt
exec python3 /app/supervisor.py

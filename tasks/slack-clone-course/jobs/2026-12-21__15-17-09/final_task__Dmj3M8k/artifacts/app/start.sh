#!/bin/sh
if ! python3 -c 'import aiohttp' 2>/dev/null; then pip install -q -r /app/requirements.txt; fi
exec python3 /app/supervisor.py

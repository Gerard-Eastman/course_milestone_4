#!/bin/sh
set -eu
cd /app
if ! python3 -c 'import aiohttp' >/dev/null 2>&1; then
    pip install -q -r /app/requirements.txt
fi
exec python3 /app/supervisor.py

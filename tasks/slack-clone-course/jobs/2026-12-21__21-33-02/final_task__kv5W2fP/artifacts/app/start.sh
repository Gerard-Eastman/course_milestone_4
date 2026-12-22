#!/bin/sh
set -eu
if ! python3 -c 'import aiohttp' >/dev/null 2>&1; then
    pip install -q -r /app/requirements.txt
fi
mkdir -p /app/data
exec python3 /app/supervisor.py

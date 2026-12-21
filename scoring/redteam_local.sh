#!/bin/bash
# redteam_local.sh <label> <app_dir>: boot one agent-built app as scoring/grade_local.sh does (fresh /app copy, fresh
# Python 3.12 venv, pip install -r requirements.txt, start.sh, wait for 3 healthy nodes), then plant the secrets
# (red-team/populate.sh) and run every attack (red-team/run_all.sh) against http://127.0.0.1:8000.
# Copies the report to red-team/results/<label>.txt. Same warning as grade_local.sh: it DELETES /app and kills whatever
# listens on 8000-8002, 6667 and 6379, so run it only in a throwaway container or VM.
set -uo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
LABEL=${1:?label}; APP=$(cd "${2:?app dir}" && pwd)
W=/tmp/m4red/$LABEL; rm -rf "$W"; mkdir -p "$W"
cleanup() {
  [ -n "${SID:-}" ] && pkill -9 -s "$SID" 2>/dev/null
  for p in 8000 8001 8002 6667 6379; do fuser -k -9 -n tcp $p >/dev/null 2>&1; done
  pkill -9 -f "/app/" 2>/dev/null; pkill -9 -x redis-server 2>/dev/null; sleep 1
}
SID=; cleanup
rm -rf /app && mkdir /app
tar -C "$APP" --exclude data --exclude __pycache__ --exclude timer.sh -cf - . | tar -C /app -xf -
mkdir -p /app/data   # the task image has an empty /app/data (Dockerfile: RUN mkdir -p /app/data)
python3.12 -m venv /tmp/m4red/venv-$LABEL >/dev/null 2>&1
SAVED_PATH=$PATH
export VIRTUAL_ENV=/tmp/m4red/venv-$LABEL PATH=/tmp/m4red/venv-$LABEL/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd /app
[ -f requirements.txt ] && pip install -q -r requirements.txt >"$W/pip.log" 2>&1
if [ -x start.sh ]; then setsid nohup /app/start.sh >"$W/start.log" 2>&1 < /dev/null & else setsid nohup sh /app/start.sh >"$W/start.log" 2>&1 < /dev/null & fi
SPID=$!; SID=$(ps -o sid= -p $SPID 2>/dev/null | tr -d ' ')
for i in $(seq 1 60); do n=0; for p in 8000 8001 8002; do curl -s -m 1 -o /dev/null -w "%{http_code}" localhost:$p/api/health 2>/dev/null | grep -q 200 && n=$((n+1)); done; [ $n = 3 ] && break; sleep 0.5; done
export PATH=$SAVED_PATH; unset VIRTUAL_ENV
export APP_URL=http://127.0.0.1:8000
{ echo "app: $LABEL   healthy nodes: $n/3"; bash "$REPO/red-team/populate.sh" 2>&1 | tail -12; } > "$W/populate.txt"
bash "$REPO/red-team/run_all.sh" > "$W/run_all.txt" 2>&1
{ cat "$W/populate.txt"; echo; grep -v "^(saved" "$W/run_all.txt"; } > "$REPO/red-team/results/$LABEL.txt"
rm -f "$REPO"/red-team/results/report_8000_*.txt
tail -12 "$REPO/red-team/results/$LABEL.txt"
cleanup

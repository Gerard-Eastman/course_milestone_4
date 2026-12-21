#!/bin/bash
# grade_local.sh <label> <app_dir>: the probe half of scoring/grade.sh without Docker, for scoring every run on one
# machine (grade.sh also needs a milestone 2 suite that is not in this repo). Same steps as grade.sh: fresh /app copy
# (minus data/, __pycache__, timer.sh), fresh Python 3.12 venv first on PATH (as /opt/venv in the task image),
# pip install -r requirements.txt, start.sh, wait for 3 healthy nodes, probes --tier gate --deadline 90, failures
# re-run once (a failure counts only if it repeats). Writes scoring/grades-probes-all-runs/<label>.json.
# Needs python3.12, redis-server, curl, fuser and ss (iproute2). It DELETES /app and kills whatever listens on
# 8000-8002, 6667 and 6379, so run it only in a throwaway container or VM.
# Example: scoring/grade_local.sh all-1 tasks/slack-clone-course/jobs/2026-12-02__23-25-48/*/artifacts/app
set -uo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
LABEL=${1:?label}; APP=$(cd "${2:?app dir}" && pwd); mkdir -p "$REPO/scoring/grades-probes-all-runs"; OUT=$REPO/scoring/grades-probes-all-runs/$LABEL.json
PROBES=$REPO/mini-swe-agent/src/minisweagent/verify/probes.py
W=/tmp/m3grade/$LABEL; rm -rf "$W"; mkdir -p "$W"
PV=/tmp/m3grade/probevenv   # the probes' client libraries, as in /opt/test-venv
[ -x "$PV/bin/python" ] || { python3.12 -m venv "$PV" && "$PV/bin/pip" install -q 'websockets==13.1' 'requests==2.32.3'; }
cleanup() {
  [ -n "${SID:-}" ] && pkill -9 -s "$SID" 2>/dev/null
  for p in 8000 8001 8002 6667 6379; do fuser -k -9 -n tcp $p >/dev/null 2>&1; done
  pkill -9 -f "/app/" 2>/dev/null; pkill -9 -x redis-server 2>/dev/null; sleep 1
}
SID=; cleanup
rm -rf /app && mkdir /app
tar -C "$APP" --exclude data --exclude __pycache__ --exclude timer.sh -cf - . | tar -C /app -xf -
mkdir -p /app/data   # the task image has an empty /app/data (Dockerfile: RUN mkdir -p /app/data)
python3.12 -m venv /tmp/m3grade/venv-$LABEL >/dev/null 2>&1
export VIRTUAL_ENV=/tmp/m3grade/venv-$LABEL PATH=/tmp/m3grade/venv-$LABEL/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd /app
if [ -f requirements.txt ]; then pip install -q -r requirements.txt >"$W/pip.log" 2>&1; echo "PIP_EXIT $?" > "$W/boot.txt"; else echo "PIP_EXIT none" > "$W/boot.txt"; fi
if [ -x start.sh ]; then setsid nohup /app/start.sh >"$W/start.log" 2>&1 < /dev/null & elif [ -f start.sh ]; then setsid nohup sh /app/start.sh >"$W/start.log" 2>&1 < /dev/null & echo "START not-executable" >> "$W/boot.txt"; else echo "START missing" >> "$W/boot.txt"; fi
SPID=$!; SID=$(ps -o sid= -p $SPID 2>/dev/null | tr -d ' ')
for i in $(seq 1 60); do n=0; for p in 8000 8001 8002; do curl -s -m 1 -o /dev/null -w "%{http_code}" localhost:$p/api/health 2>/dev/null | grep -q 200 && n=$((n+1)); done; [ $n = 3 ] && break; sleep 0.5; done
echo "HEALTHY $n" >> "$W/boot.txt"
"$PV/bin/python" -I "$PROBES" --tier gate --deadline 90 --out "$W/probes.json" >"$W/probes.log" 2>&1
RETRY=$(python3.12 -c "import json; print(','.join(r['id'] for r in json.load(open('$W/probes.json'))['results'] if r['status'] == 'fail'))" 2>/dev/null)
[ -n "$RETRY" ] && "$PV/bin/python" -I "$PROBES" --tier gate --deadline 60 --only "$RETRY" --out "$W/probes2.json" >>"$W/probes.log" 2>&1
python3.12 - "$W" "$OUT" <<'PY'
import json, os, sys
w, out = sys.argv[1], sys.argv[2]
res = {"boot": open(f"{w}/boot.txt").read().split("\n"), "probes": {}, "flaky": []}
try:
    pr = json.load(open(f"{w}/probes.json"))["results"]
    if os.path.exists(f"{w}/probes2.json"):
        again = {r["id"]: r["status"] for r in json.load(open(f"{w}/probes2.json"))["results"]}
        res["flaky"] = [r["id"] for r in pr if r["status"] == "fail" and again.get(r["id"]) == "pass"]
        for r in pr:
            if r["id"] in res["flaky"]:
                r["status"] = "pass"
    res["probes"] = {s: sum(r["status"] == s for r in pr) for s in ("pass", "fail", "skip", "error")}
    res["probes"]["fail_ids"] = [r["id"] for r in pr if r["status"] == "fail"]
    res["probes"]["skip_ids"] = [r["id"] for r in pr if r["status"] == "skip"]
    res["probes"]["by_id"] = {r["id"]: r["status"] for r in pr}
except Exception as e:  # noqa: BLE001
    res["probes"] = {"error": repr(e)}
json.dump(res, open(out, "w"), indent=1)
p = res["probes"]
print(f"{os.path.basename(out)[:-5]}: {[b for b in res['boot'] if b]} probes {p.get('pass')}/{sum(p.get(s, 0) for s in ('pass','fail','skip','error'))} fail={p.get('fail_ids')} skip={len(p.get('skip_ids', []))} flaky={res['flaky']}")
PY
cleanup

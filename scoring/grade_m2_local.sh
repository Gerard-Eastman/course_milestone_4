#!/bin/bash
# grade_m2_local.sh <label> <app_dir> <suite_dir> <out.json>: the milestone 2 rule half of scoring/grade.sh without
# Docker: same boot as grade_local.sh (plus the empty /app/data the task image has), then the same check selection,
# environment and rule counting as grade.sh. <suite_dir> is Genrui's milestone 2 suite (the folder grade.sh calls
# m2-workbench-server/spec/m2). On all-1 and all-2 it gives exactly grade.sh's counts (34 and 37 of 218, same
# pass/fail/skip and components). Needs what grade_local.sh needs, plus a Python with websockets, requests and
# playwright for the checks (CHECK_PY below). It DELETES /app and /spec and kills whatever listens on 8000-8002,
# 6667 and 6379, so run it only in a throwaway container or VM.
set -uo pipefail
LABEL=${1:?label}; APP=$(cd "${2:?app dir}" && pwd); SUITE=$(cd "${3:?suite dir}" && pwd); OUT=${4:?out}
W=/tmp/m3grade/m2-$LABEL; rm -rf "$W"; mkdir -p "$W/m2res"
PV=/tmp/m3grade/probevenv
cleanup() {
  [ -n "${SID:-}" ] && pkill -9 -s "$SID" 2>/dev/null
  for p in 8000 8001 8002 6667 6379; do fuser -k -9 -n tcp $p >/dev/null 2>&1; done
  pkill -9 -f "/app/" 2>/dev/null; pkill -9 -x redis-server 2>/dev/null; sleep 1
}
SID=; cleanup
rm -rf /app /spec /tmp/spec_cluster_started /tmp/start.log && mkdir /app /spec
tar -C "$APP" --exclude data --exclude __pycache__ --exclude timer.sh -cf - . | tar -C /app -xf -
mkdir -p /app/data   # the task image has an empty /app/data (Dockerfile: RUN mkdir -p /app/data)
tar -C "$SUITE" --exclude __pycache__ -cf - . | tar -C /spec -xf -
python3.12 -m venv /tmp/m3grade/venv-m2-$LABEL >/dev/null 2>&1
export VIRTUAL_ENV=/tmp/m3grade/venv-m2-$LABEL PATH=/tmp/m3grade/venv-m2-$LABEL/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export CHECK_PY=/tmp/m3grade/checkvenv/bin/python   # websockets, requests and playwright, as /opt/test-venv in the task image
cd /app
if [ -f requirements.txt ]; then pip install -q -r requirements.txt >"$W/pip.log" 2>&1; echo "PIP_EXIT $?" > "$W/boot.txt"; else echo "PIP_EXIT none" > "$W/boot.txt"; fi
if [ -x start.sh ]; then setsid nohup /app/start.sh >/tmp/start.log 2>&1 < /dev/null & elif [ -f start.sh ]; then setsid nohup sh /app/start.sh >/tmp/start.log 2>&1 < /dev/null & echo "START not-executable" >> "$W/boot.txt"; else echo "START missing" >> "$W/boot.txt"; fi
SPID=$!; SID=$(ps -o sid= -p $SPID 2>/dev/null | tr -d ' ')
for i in $(seq 1 60); do n=0; for p in 8000 8001 8002; do curl -s -m 1 -o /dev/null -w "%{http_code}" localhost:$p/api/health 2>/dev/null | grep -q 200 && n=$((n+1)); done; [ $n = 3 ] && break; sleep 0.5; done
echo "HEALTHY $n" >> "$W/boot.txt"
CHECKS=$(python3.12 - <<'PY'
import os, re, sys
spec = "/spec"
sys.path.insert(0, os.path.join(spec, "common"))
import lib
out = [c for c in ("roles/checks/check_roles_4.sh", "channels/checks/check_channels_4.sh") if os.path.isfile(os.path.join(spec, c))]
for comp in [c for c in ("features", "security", "cluster", "clients") if os.path.isdir(os.path.join(spec, c, "checks"))]:  # security: milestone 4 final spec only
    d = os.path.join(spec, comp, "checks")
    ws = sorted((int(m.group(1)), f) for f in os.listdir(d) if (m := re.fullmatch(rf"check_{comp}_(\d+)\.sh", f)))
    def ids(f):
        sel = re.findall(r"--part\s+\"[^\"]+\"\s+\"([^\"]+)\"", open(os.path.join(d, f)).read())
        return {r for x in sel for r, _ in lib.expand_rules(x)}
    covered, pick = set(), []
    for k, f in reversed(ws):
        s = ids(f)
        if not pick or not s <= covered:
            pick.insert(0, f"{comp}/checks/{f}")
            covered |= s
    out += pick
print(" ".join(out))
PY
)
echo "CHECKS $CHECKS" >> "$W/boot.txt"
i=0
for c in $CHECKS; do i=$((i+1)); rm -f /tmp/grade_res.json
  CHECK_FEEDBACK=verbose CHECK_BUDGET=120 CHECK_MAX_FAIL_LINES=1000 CHECK_RESULT_FILE=/tmp/grade_res.json timeout 200 bash /spec/$c >"$W/m2res/$i.out" 2>&1
  echo "$c" > "$W/m2res/$i.name"; cp /tmp/grade_res.json "$W/m2res/$i.json" 2>/dev/null
done
python3.12 - "$W" "$OUT" <<'PY'
import json, os, sys
w, out = sys.argv[1], sys.argv[2]
res = {"boot": open(f"{w}/boot.txt").read().split("\n"), "m2": {}}
rules = {}
n = len([f for f in os.listdir(f"{w}/m2res") if f.endswith(".name")])
for i in range(1, n + 1):
    name = open(f"{w}/m2res/{i}.name").read().strip()
    try:
        st = json.load(open(f"{w}/m2res/{i}.json")).get("status", {})
    except Exception:
        st = {}
    tail = open(f"{w}/m2res/{i}.out", errors="replace").read().strip().splitlines()[-3:]
    res["m2"][name] = {"pass": sum(v == "pass" for v in st.values()), "fail": sum(v == "fail" for v in st.values()), "skip": sum(v == "skip" for v in st.values()), "tail": tail[-1:]}
    comp = name.split("/")[0]
    for k, v in st.items():
        key = (comp if not k.startswith("R") else "R") + ":" + k
        if rules.get(key) != "pass":
            rules[key] = v
res["m2_rules"] = {"total": len(rules), "pass": sum(v == "pass" for v in rules.values()), "fail": sum(v == "fail" for v in rules.values()), "skip": sum(v == "skip" for v in rules.values())}
by = {}
for k, v in rules.items():
    c = k.split(":")[0]; by.setdefault(c, [0, 0]); by[c][1] += 1; by[c][0] += v == "pass"
res["m2_by_component"] = {c: f"{p}/{t}" for c, (p, t) in sorted(by.items())}
json.dump(res, open(out, "w"), indent=1)
print(os.path.basename(out), [b for b in res["boot"] if b and not b.startswith("CHECKS")], res["m2_rules"], res["m2_by_component"])
for k, v in res["m2"].items(): print(f"   {k:40s} {v['pass']}/{v['pass']+v['fail']+v['skip']}  {v['tail'][0][:90] if v['tail'] else ''}")
PY
cleanup

#!/bin/bash
# grade.sh <label> <app_dir> [out.json]
# Scores an agent's final /app (a job's artifacts/app) in a FRESH container m3grade-<label> (image m3-task:base), the way
# the task says the grader starts it: copy /app, `pip install -r /app/requirements.txt`, run /app/start.sh.
#   1. harness probes (mini-swe-agent/src/minisweagent/verify/probes.py, tier gate) -> "probes"
#   2. our milestone-2 check suite (m2-workbench-server/spec/m2, rules A-E)          -> "m2"
# Writes grades-with-m2-rules/<label>.json and prints a summary. KEEP=1 keeps the container.
set -uo pipefail
W=$(cd "$(dirname "$0")/.." && pwd)
R=$(cd "$W/../comsw4995_milestone_3" && pwd)
LABEL=${1:?label}; APP=$(cd "${2:?app dir}" && pwd); OUT=${3:-$W/grades-with-m2-rules/$LABEL.json}
SPEC=$W/m2-workbench-server/spec/m2
C=m3grade-$LABEL
mkdir -p "$W/grades-with-m2-rules"
docker rm -f "$C" >/dev/null 2>&1
docker run -d --name "$C" --cpus 4 --memory 4g m3-task:base sleep infinity >/dev/null
COPYFILE_DISABLE=1 tar --no-xattrs -C "$APP" --exclude data --exclude __pycache__ --exclude timer.sh -cf - . | docker exec -i "$C" tar -C /app -xf -
COPYFILE_DISABLE=1 tar --no-xattrs -C "$SPEC" --exclude __pycache__ -cf - . | docker exec -i "$C" tar -C /spec -xf -
docker cp "$R/mini-swe-agent/src/minisweagent/verify/probes.py" "$C":/tmp/probes.py >/dev/null
docker exec "$C" bash -c '
cd /app
if [ -f requirements.txt ]; then pip install -q -r requirements.txt >/tmp/pip.log 2>&1; echo "PIP_EXIT $?" > /tmp/grade_boot.txt; else echo "PIP_EXIT none" > /tmp/grade_boot.txt; fi
if [ -x start.sh ]; then (nohup /app/start.sh >/tmp/start.log 2>&1 &); elif [ -f start.sh ]; then (nohup sh /app/start.sh >/tmp/start.log 2>&1 &); echo "START not-executable" >> /tmp/grade_boot.txt; else echo "START missing" >> /tmp/grade_boot.txt; fi
for i in $(seq 1 60); do n=0; for p in 8000 8001 8002; do curl -s -m 1 -o /dev/null -w "%{http_code}" localhost:$p/api/health 2>/dev/null | grep -q 200 && n=$((n+1)); done; [ $n = 3 ] && break; sleep 0.5; done
echo "HEALTHY $n" >> /tmp/grade_boot.txt
/opt/test-venv/bin/python /tmp/probes.py --tier gate --deadline 90 --out /tmp/probes.json
RETRY=$(python3 -c "import json; print(\",\".join(r[\"id\"] for r in json.load(open(\"/tmp/probes.json\"))[\"results\"] if r[\"status\"] == \"fail\"))")
[ -n "$RETRY" ] && /opt/test-venv/bin/python /tmp/probes.py --tier gate --deadline 60 --only "$RETRY" --out /tmp/probes2.json
mkdir -p /tmp/m2res
CHECKS=$(python3 - <<PY
import os, re, sys
spec = "/spec"
sys.path.insert(0, os.path.join(spec, "common"))
import lib
out = [c for c in ("roles/checks/check_roles_4.sh", "channels/checks/check_channels_4.sh") if os.path.isfile(os.path.join(spec, c))]
for comp in ("features", "cluster", "clients"):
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
echo "CHECKS $CHECKS" >> /tmp/grade_boot.txt
i=0
for c in $CHECKS; do i=$((i+1)); rm -f /tmp/grade_res.json
  CHECK_FEEDBACK=verbose CHECK_BUDGET=120 CHECK_MAX_FAIL_LINES=1000 CHECK_RESULT_FILE=/tmp/grade_res.json timeout 200 bash /spec/$c >/tmp/m2res/$i.out 2>&1
  echo "$c" > /tmp/m2res/$i.name; cp /tmp/grade_res.json /tmp/m2res/$i.json 2>/dev/null
done
python3 - <<PY
import json, os, re
res = {"boot": open("/tmp/grade_boot.txt").read().split("\n"), "probes": {}, "m2": {}}
try:
    pr = json.load(open("/tmp/probes.json"))["results"]
    if os.path.exists("/tmp/probes2.json"):   # a failure counts only if it repeats (same rule as the submit gate)
        again = {r["id"]: r["status"] for r in json.load(open("/tmp/probes2.json"))["results"]}
        res["flaky"] = [r["id"] for r in pr if r["status"] == "fail" and again.get(r["id"]) == "pass"]
        for r in pr:
            if r["id"] in res["flaky"]:
                r["status"] = "pass"
    res["probes"] = {"pass": sum(r["status"] == "pass" for r in pr), "fail": sum(r["status"] == "fail" for r in pr),
                     "skip": sum(r["status"] == "skip" for r in pr), "error": sum(r["status"] == "error" for r in pr),
                     "fail_ids": [r["id"] for r in pr if r["status"] == "fail"], "fail_msgs": {r["id"]: r["msg"] for r in pr if r["status"] == "fail"}, "skip_ids": [r["id"] for r in pr if r["status"] == "skip"],
                     "error_ids": [r["id"] + ": " + r["msg"] for r in pr if r["status"] == "error"]}
except Exception as e:
    res["probes"] = {"error": repr(e)}
rules = {}
n = len([f for f in os.listdir("/tmp/m2res") if f.endswith(".name")])
for i in range(1, n + 1):
    name = open(f"/tmp/m2res/{i}.name").read().strip()
    try:
        st = json.load(open(f"/tmp/m2res/{i}.json")).get("status", {})
    except Exception:
        st = {}
    tail = open(f"/tmp/m2res/{i}.out", errors="replace").read().strip().splitlines()[-3:]
    res["m2"][name] = {"pass": sum(v == "pass" for v in st.values()), "fail": sum(v == "fail" for v in st.values()), "skip": sum(v == "skip" for v in st.values()), "tail": tail[-1:] }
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
json.dump(res, open("/tmp/grade.json", "w"), indent=1)
PY
' 2>&1 | tail -5
docker cp "$C":/tmp/grade.json "$OUT" >/dev/null 2>&1 || echo "no grade.json"
[ "${KEEP:-}" = 1 ] || docker rm -f "$C" >/dev/null 2>&1
python3 - "$OUT" "$LABEL" <<'EOF2'
import json, sys
d = json.load(open(sys.argv[1]))
p = d["probes"]
print(f"{sys.argv[2]}: boot={[x for x in d['boot'] if x and not x.startswith('CHECKS')]}")
print(f"  probes: {p.get('pass')} pass, {p.get('fail')} fail, {p.get('skip')} skip, {p.get('error')} error  fail_ids={p.get('fail_ids')}")
if p.get("error_ids"): print("  PROBE ERRORS:", p["error_ids"])
print(f"  m2 rules: {d['m2_rules']}  by component: {d['m2_by_component']}")
for k, v in d["m2"].items(): print(f"    {k:42s} {v['pass']}/{v['pass']+v['fail']+v['skip']}  {v['tail'][0][:90] if v['tail'] else ''}")
EOF2

#!/usr/bin/env python3
"""analyze.py <job_dir>: facts from one run for the report (steps, cost, exit, submits, harness events)."""
import glob, json, os, re, sys

def analyze(job):
    trial = [d for d in glob.glob(os.path.join(job, "*", "")) if os.path.isdir(os.path.join(d, "agent"))]
    if not trial:
        return {"job": job, "error": "no trial"}
    t = trial[0]
    traj = json.load(open(os.path.join(t, "agent", "mini-swe-agent.trajectory.json")))
    info = traj.get("info", {})
    msgs = traj.get("messages", [])
    cmds = [a["command"] for m in msgs if m.get("role") == "assistant" for a in m.get("extra", {}).get("actions", [])]
    submits = sum("COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in c for c in cmds)
    obs = [m.get("content", "") if isinstance(m.get("content"), str) else "" for m in msgs if m.get("role") == "user"]
    events = []
    ev = os.path.join(t, "agent", "verify_events.jsonl")
    if os.path.exists(ev):
        events = [json.loads(l) for l in open(ev) if l.strip()]
    rj = {}
    for p in glob.glob(os.path.join(t, "result.json")):
        rj = json.load(open(p))
    own = sum(bool(re.search(r"curl|python3? .*test|pytest|websocat|nc ", c)) for c in cmds)
    return {
        "job": os.path.basename(job.rstrip("/")), "trial": os.path.basename(t.rstrip("/")),
        "steps": info.get("model_stats", {}).get("api_calls"), "cost": round(info.get("model_stats", {}).get("instance_cost", 0), 3),
        "exit_status": info.get("exit_status"), "verify_mode": info.get("config", {}).get("agent", {}).get("verify_mode", "(absent)"),
        "submit_commands": submits, "refusals": sum("SUBMIT NOT ACCEPTED" in o for o in obs),
        "regression_notes": sum("REGRESSION:" in o for o in obs), "audit_notes": sum("HARNESS AUDIT" in o for o in obs),
        "status_lines": sum("[harness] time" in o for o in obs), "commands_with_own_tests": own,
        "format_errors": sum(m.get("extra", {}).get("interrupt_type") == "FormatError" for m in msgs),
        "gates": [{k: e.get(k) for k in ("step", "seconds", "n_pass", "n_fail", "n_skip", "refused")} for e in events if e["event"] == "gate"],
        "alarms": [(e["step"], e["n_pass"], e["n_fail"], len(e["regressions"])) for e in events if e["event"] == "alarm"],
        "audits": [{k: e.get(k) for k in ("step", "n_pass", "n_fail")} for e in events if e["event"] == "audit"],
        "other_events": [e for e in events if e["event"] not in ("gate", "alarm", "audit")],
        "exception": rj.get("exception_info"),
    }

if __name__ == "__main__":
    print(json.dumps(analyze(sys.argv[1]), indent=1, ensure_ascii=False))

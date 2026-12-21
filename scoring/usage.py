#!/usr/bin/env python3
"""usage.py <job_dir> [...]: how a run used improvements 1 (memory) and 3 (checkpoints), on top of analyze.py's facts.

Per run: the three switches, steps, cost, submits; memory commands by kind, the ledger at the end (done/skipped/
open, notes) and how often the full open list was shown; ckpt commands by kind, checkpoints saved, gate results
recorded on checkpoints, hints about a worse check, and whether the harness shipped the best checked code.
"""
import glob
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyze import analyze  # noqa: E402


def _jsonl(path):
    return [json.loads(line) for line in open(path) if line.strip()] if os.path.exists(path) else []


def _subcommands(cmds, tool):
    """Count `tool <sub>` uses, also inside compound commands (`mem done 3 && ckpt list`)."""
    found = Counter()
    for c in cmds:
        for m in re.finditer(rf"(?:^|[;&|(\s]){tool}\s+(\w+)", c):
            found[m.group(1)] += 1
        if re.search(rf"(?:^|[;&|(\s]){tool}\s*($|[;&|)])", c):
            found["(bare)"] += 1
    return dict(found)


def usage(job):
    base = analyze(job)
    trial = [d for d in glob.glob(os.path.join(job, "*", "")) if os.path.isdir(os.path.join(d, "agent"))][0]
    agent = os.path.join(trial, "agent")
    traj = json.load(open(os.path.join(agent, "mini-swe-agent.trajectory.json")))
    cfg = traj.get("info", {}).get("config", {}).get("agent", {})
    msgs = traj.get("messages", [])
    cmds = [a["command"] for m in msgs if m.get("role") == "assistant" for a in m.get("extra", {}).get("actions", [])]
    obs = [m.get("content", "") if isinstance(m.get("content"), str) else "" for m in msgs if m.get("role") == "user"]
    out = {k: base[k] for k in ("job", "trial", "steps", "cost", "exit_status", "submit_commands", "refusals", "gates")}
    out["switches"] = {"verify_mode": cfg.get("verify_mode", "(absent)"), "enable_memory": cfg.get("enable_memory", False),
                       "enable_checkpoints": cfg.get("enable_checkpoints", False)}
    if out["switches"]["enable_memory"]:
        ledger = {}
        if os.path.exists(os.path.join(agent, "memory_ledger.json")):
            ledger = json.load(open(os.path.join(agent, "memory_ledger.json")))
        status = ledger.get("status", {})
        events = _jsonl(os.path.join(agent, "memory_events.jsonl"))
        out["memory"] = {
            "mem_commands": _subcommands(cmds, "mem"),
            "commands_using_mem": sum(bool(re.search(r"(?:^|[;&|(\s])mem(\s|$)", c)) for c in cmds),
            "final_done": sum(v == "done" for v in status.values()), "final_skipped": sum(v == "skip" for v in status.values()),
            "items": len(ledger.get("items", [])), "notes": ledger.get("notes", []),
            "full_lists_shown": sum(e.get("full", False) for e in events if e["event"] == "render"),
            "first_mem_step": next((e["step"] for e in events if e.get("mem_command")), None),
            "errors": [e for e in events if e["event"] == "error"],
        }
    if out["switches"]["enable_checkpoints"]:
        events = _jsonl(os.path.join(agent, "checkpoint_events.jsonl"))
        index = {}
        if os.path.exists(os.path.join(agent, "checkpoint_index.json")):
            index = json.load(open(os.path.join(agent, "checkpoint_index.json")))
        out["checkpoints"] = {
            "ckpt_commands": _subcommands(cmds, "ckpt"),
            "commands_using_ckpt": sum(bool(re.search(r"(?:^|[;&|(\s])ckpt(\s|$)", c)) for c in cmds),
            "saved": len(index.get("checkpoints", [])), "auto": sum(e["event"] == "auto" for e in events),
            "gates_recorded": [(e["gate"], e["n_pass"], e["n"]) for e in events if e["event"] == "gate"],
            "worse_check_hints": sum("fewer than check" in o for o in obs),
            "final": [e for e in events if e["event"].startswith("final_")],
            "errors": [e for e in events if e["event"] == "error"],
        }
    # milestone 4: what the harness did on its own
    info = traj.get("info", {})
    vev = _jsonl(os.path.join(agent, "verify_events.jsonl"))
    cev = _jsonl(os.path.join(agent, "checkpoint_events.jsonl"))
    out["switches"].update({k: cfg.get(k, False) for k in ("memory_auto", "gate_persist", "security_checks", "check_every_minutes", "rollback_retry", "compress_context")})
    out["milestone4"] = {
        "live_checks": [(e["step"], e["n_pass"], e["n_fail"]) for e in vev if e["event"] == "live_check"],
        "final_check": [{k: e.get(k) for k in ("ran", "why", "status", "n_pass", "n_fail")} for e in vev if e["event"] == "final_check"],
        "time_guard": [e["elapsed"] for e in vev if e["event"] == "time_guard"],
        "rollbacks": [{k: e.get(k) for k in ("step", "gate", "n_pass", "best", "attempt", "restarted")} for e in cev if e["event"] == "rolled_back"],
        "cause_notes": [n for n in (out.get("memory") or {}).get("notes", []) if n.lower().startswith("cause")],
        "compress": info.get("compress"),
        "ended_by": (msgs[-1].get("extra", {}) if msgs else {}).get("ended_by"),
    }
    return out


if __name__ == "__main__":
    print(json.dumps([usage(j) for j in sys.argv[1:]], indent=1, ensure_ascii=False))

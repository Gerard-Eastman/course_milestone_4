#!/usr/bin/env python3
"""replay_compaction.py <job_dir> [...]: what improvement 4 (context compaction) would have sent in a finished run.

Replays a saved trajectory: before every model call it builds the conversation up to that point, passes it
through minisweagent.compress.Compactor, and adds up the characters of the full and of the compacted
conversation. Cost is 97% input tokens in these runs, so the new cost is estimated as
cost * (0.03 + 0.97 * sent / full). This is an estimate: it assumes the agent would have taken the same steps.
Run it with a Python that has mini-swe-agent installed (uv run python scoring/replay_compaction.py ...).
"""
import glob
import json
import os
import sys

from minisweagent.compress import Compactor


def replay(job: str) -> dict:
    path = glob.glob(os.path.join(job, "*", "agent", "mini-swe-agent.trajectory.json"))[0]
    traj = json.load(open(path))
    msgs, comp = traj["messages"], Compactor()
    size = lambda ms: sum(len(m["content"]) for m in ms if isinstance(m.get("content"), str))  # noqa: E731
    full = sent = 0
    for i, m in enumerate(msgs):
        if m.get("role") == "assistant":
            full += size(msgs[:i])
            sent += size(comp.view(msgs[:i]))
    cost = traj["info"]["model_stats"]["instance_cost"]
    return {"job": os.path.basename(job.rstrip("/")), "steps": comp.calls, "cost": round(cost, 2), "saved_fraction": round(1 - sent / full, 3),
            "estimated_cost": round(cost * (0.03 + 0.97 * sent / full), 2)}


if __name__ == "__main__":
    rows = [replay(j) for j in sys.argv[1:]]
    for r in rows:
        print(r)
    if rows:
        print(f"total: ${sum(r['cost'] for r in rows):.2f} -> ${sum(r['estimated_cost'] for r in rows):.2f}")

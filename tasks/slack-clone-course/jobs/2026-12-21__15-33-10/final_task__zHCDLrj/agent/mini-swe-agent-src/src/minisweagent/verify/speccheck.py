"""The final checks a spec brings along (/spec/<component>/checks/check_<component>_<N>.sh), run by the submit gate.

Milestone 4: with every contract probe passing, the agent used to submit with half of its time and budget unspent
while checks in /spec still failed. The gate now runs those checks itself and refuses the submit while they fail
and time and budget remain (see VerifyingEnvironment._on_submit).

`select` picks, per component, the highest-numbered check and then any lower one that tests rules the picked ones
do not (the same selection as scoring/grade.sh). `run` executes one check and counts its rules. An empty /spec
gives no checks, so the gate then behaves exactly as before.
"""

import json
import os
import re
import signal
import subprocess
import tempfile
import time
from pathlib import Path

NAME = re.compile(r"check_(.+)_(\d+)\.sh")
PART = re.compile(r"--part\s+\"[^\"]+\"\s+\"([^\"]+)\"")
RANGE = re.compile(r"(.*?)(\d+)-\1(\d+)")
RESULT = re.compile(r"^RESULT: (\d+) passed, (\d+) failed, (\d+) skipped", re.M)
RANK = {"pass": 0, "skip": 1, "fail": 2}
NOISE = ("same failure as", "not tested:")  # follow-up failures: the first failure of a chain says what to fix


def rule_ids(script: Path) -> set[str]:
    """The rule ids a check script selects ("E40-E73" -> E40 .. E73, "M0-1-M0-4" -> M0-1 .. M0-4)."""
    ids: set[str] = set()
    try:
        text = script.read_text(errors="replace")
    except OSError:
        return ids
    for selection in PART.findall(text):
        for item in selection.split(","):
            item = item.strip()
            if m := RANGE.fullmatch(item):
                ids |= {f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)}
            elif item:
                ids.add(item)
    return ids


def select(spec: Path) -> list[Path]:
    by_component: dict[str, list[tuple[int, Path]]] = {}
    for f in sorted(spec.glob("*/checks/check_*_*.sh")):
        if m := NAME.fullmatch(f.name):
            by_component.setdefault(f.parent.parent.name, []).append((int(m.group(2)), f))
    picked: list[Path] = []
    # a cluster check stops nodes, so it runs after the others
    for component in sorted(by_component, key=lambda c: ("cluster" in c.lower(), c)):
        covered: set[str] = set()
        mine: list[Path] = []
        for _, f in sorted(by_component[component], reverse=True):
            ids = rule_ids(f)
            if not mine or (ids and not ids <= covered):
                mine.insert(0, f)
                covered |= ids
        picked += mine
    return picked


def run(script: Path, env: dict[str, str], timeout: float = 60) -> dict:
    """Run one check against the running cluster. Never restarts the cluster (CHECK_NO_RESTART)."""
    t0 = time.time()
    fd, result_file = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    os.unlink(result_file)
    proc = subprocess.Popen(
        ["bash", str(script)], cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        start_new_session=True, env={**env, "CHECK_RESULT_FILE": result_file, "CHECK_NO_RESTART": "1", "CHECK_MAX_FAIL_LINES": "12"},
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # a browser the check started must not outlive it
        except OSError:
            pass
        out, _ = proc.communicate()
        code = 124
    status: dict[str, str] = {}
    try:
        status = {str(k): v for k, v in json.loads(Path(result_file).read_text()).get("status", {}).items() if v in RANK}
    except (OSError, ValueError, AttributeError):
        pass
    finally:
        Path(result_file).unlink(missing_ok=True)
    if status:
        counts = [sum(v == k for v in status.values()) for k in ("pass", "fail", "skip")]
    elif m := RESULT.search(out or ""):
        counts = [int(m.group(i)) for i in (1, 2, 3)]
    else:  # a check in another format: its exit code is all there is
        counts = [1, 0, 0] if code == 0 else [0, 1, 0]
    lines = [line.strip()[:260] for line in (out or "").splitlines() if line.startswith("FAIL ")]
    if code == 124:
        lines.insert(0, f"FAIL the check did not finish within {timeout:.0f} s")
    return {"name": "/".join(script.parts[-3:]), "n_pass": counts[0], "n_fail": counts[1], "n_skip": counts[2], "status": status,
            "lines": lines, "code": code, "seconds": round(time.time() - t0, 1)}


def merge(checks: list[dict]) -> dict:
    """One result for the gate. A rule two checks report counts once (a failure wins), as in scoring/grade.sh."""
    rules: dict[str, str] = {}
    for c in checks:
        for rule, state in c["status"].items():
            if rule not in rules or RANK[state] > RANK[rules[rule]]:
                rules[rule] = state
    loose = [c for c in checks if not c["status"]]  # checks without per-rule results are added as they are
    count = lambda key, state: sum(v == state for v in rules.values()) + sum(c[key] for c in loose)  # noqa: E731
    return {"n_pass": count("n_pass", "pass"), "n_fail": count("n_fail", "fail"), "n_skip": count("n_skip", "skip"),
            "checks": [{k: c[k] for k in ("name", "n_pass", "n_fail", "n_skip", "code", "seconds")} for c in checks],
            "lines": {c["name"]: c["lines"] for c in checks if c["lines"]}}


def shown_lines(spec: dict, limit: int) -> list[str]:
    """Failure lines for the refusal: the first failures of every failing check in turn, causes before follow-ups."""
    queues = [sorted(lines, key=lambda line: any(n in line for n in NOISE)) for lines in spec["lines"].values()]
    out: list[str] = []
    while len(out) < limit and any(queues):
        for q in queues:
            if q and len(out) < limit:
                out.append(q.pop(0))
    return out

#!/usr/bin/env python3
"""Runs one or more check scripts as ONE check: one time budget, one cluster step, ONE final RESULT line.
Test tooling for the bash wrappers in <component>/checks/ (the wrappers call it; the agent never runs it by hand).

COMPONENT WRAPPERS (every component writes its check_<comp>_<k>.sh exactly like this; C/D/E too):

    #!/bin/bash
    # usage: bash /spec/<comp>/checks/check_<comp>_<k>.sh
    # Checks <comp> stages 1-<k>: <rule ids>.
    D=$(dirname "$0")
    . "$D/lib.sh"
    exec "$PY" "$D/../../common/run_checks.py" --scope "<ids>" --part "$D/check_<comp>.py" "<ids>" 1

  and <comp>/checks/lib.sh (identical in every component; the mode is the one word on the FEEDBACK line):

    FEEDBACK=verbose
    export CHECK_FEEDBACK="$FEEDBACK" PYTHONDONTWRITEBYTECODE=1
    (+ the python selection: $CHECK_PY, else /opt/test-venv/bin/python, else python3, into PY)

  A wrapper may also `export CHECK_FEEDBACK="$FEEDBACK"` itself after sourcing lib.sh (same effect). A wrapper never
  names the mode, never passes "$@" (the agent's arguments are ignored) and never mentions -v / --rules.

usage: run_checks.py [--full] [--scope IDS] --part SCRIPT SELECTION WEIGHT[:MAX] [--part ...] [-- ignored...]
  SCRIPT     a check .py (path as the wrapper computed it)
  SELECTION  the rule ids this part runs (full ids; ranges like A1-A5 or M0-1-M0-4)
  WEIGHT     share of the remaining time; time a part does not use passes to the later parts
  MAX        optional cap in seconds on the part's deadline (keeps a failing WebSocket part from using the whole budget)
  --scope    exported as CHECK_SCOPE to every part (staged checks); without it CHECK_SCOPE is removed
  --full     verbose mode whatever CHECK_FEEDBACK says (the regression suite)
  after --   ignored (M2: the agent gets no rule selection and no PASS lines)

Testing mode, env CHECK_FEEDBACK (set by the component's lib.sh):
  verbose (default, also any unknown value): FAIL lines (rule id, what, request, expected, actual; at most
      CHECK_MAX_FAIL_LINES = 8 in total, then ONE line "MORE FAIL <n> more failing rules: <ids>"), SKIP lines,
      the restart line(s), then RESULT. Never a HINT line, never a mention of -v / --rules.
  score_only: the ONLY output is "RESULT: p passed, f failed, s skipped in Ts" (no FAIL/SKIP lines, no restart
      output, no tracebacks: stderr goes to /dev/null). Same tests, same exit code.

1. Cluster health once. On Linux, unless CHECK_NO_RESTART is set: a node down or a *.py/*.sql/start.sh under APP_DIR
   newer than the marker runs common/restart.sh (bounded by the budget), then health again.
2. Parts run in order with CHECK_DEADLINE = their share and CHECK_NO_RESTART=1. Their FAIL/SKIP lines are passed
   through as they come (verbose mode). Their per-rule results are merged (a rule reported by two checks counts once:
   FAIL wins, then SKIP) into one "RESULT: p passed, f failed, s skipped in Ts". Exit 0 iff 0 failed and 0 skipped.
Internal env for our own tools (never in agent-facing text): CHECK_BUDGET (27) seconds for the whole wrapper
including a restart; CHECK_RULES narrows every part's SELECTION; CHECK_VERBOSE=1 passes PASS lines through
(verbose mode only); CHECK_MAX_FAIL_LINES (8); CHECK_RESULT_FILE: write {"status": {rid: pass|fail|skip},
"detail": {rid: first FAIL/SKIP text}} there as JSON (regression suite, grade_app.sh).
"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

T_START = time.monotonic()
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

FULL = "--full" in sys.argv   # the regression suite: always full detail, whatever the environment says
QUIET = not FULL and (os.environ.get("CHECK_FEEDBACK") or "").strip() == "score_only"
if QUIET:   # score_only: nothing but the RESULT line, not even a traceback
    try:
        sys.stderr = open(os.devnull, "w")
        os.dup2(sys.stderr.fileno(), 2)
    except OSError:
        pass
BUDGET = float(os.environ.get("CHECK_BUDGET") or 27)
END = T_START + BUDGET - 0.7          # margin: wrapper + interpreter start before T_START, exit after the last part
PART_OVERHEAD = 0.4                   # a part's interpreter start before its deadline clock starts, and its exit
MIN_PART = 1.0                        # a part with less time than this is not started (its rules -> SKIP)
MAX_FAIL = int(os.environ.get("CHECK_MAX_FAIL_LINES") or 8)
RESULT_RE = re.compile(r"^RESULT: (\d+) passed, (\d+) failed, (\d+) skipped")
LINE_RE = re.compile(r"^(FAIL|SKIP) (\S+)")
_PRE = {"M0": 0, "M0-": 0, "R": 1, "A": 2, "B": 3}
SHOWN = []          # rule ids that got a FAIL line on screen
DETAIL = {}         # rule id -> (kind, first FAIL text, else first SKIP text)   (CHECK_RESULT_FILE)
_LOCK = threading.Lock()
FAILS_PRINTED = [0]


def _cmp(ids):
    """Sorted (M0, R, A, B, others; by number) and compressed: 'R8-R11,B1-B36'."""
    def key(rid):
        p, n = lib._split_id(rid)
        return (_PRE.get(p, 9), p, n if n is not None else -1)
    return lib._compress(sorted(ids, key=key))


def out(line):
    """Print one line (<= 200 chars). score_only prints only RESULT lines."""
    if QUIET and not line.startswith("RESULT: "):
        return
    try:
        print(lib._one_line(line), flush=True)
    except (BrokenPipeError, ValueError):   # the reader (e.g. head) is gone
        lib._quiet_exit(1)


def note(line):
    """A FAIL/SKIP line: remember its detail, apply the FAIL line cap, print it (verbose)."""
    m = LINE_RE.match(line)
    if m:
        kind, rid = m.groups()
        rest = line[len(kind) + 1 + len(rid):].strip()
        with _LOCK:
            old = DETAIL.get(rid)
            if old is None or (kind == "FAIL" and old[0] != "FAIL"):
                DETAIL[rid] = (kind, rest)
            if kind == "FAIL" and not rid.startswith("CHECK") and rid != "M0":
                if rid not in SHOWN:
                    if FAILS_PRINTED[0] >= MAX_FAIL:
                        return
                    FAILS_PRINTED[0] += 1
                    SHOWN.append(rid)
    out(line)


def elapsed():
    return time.monotonic() - T_START


def parse_args(argv):
    parts, scope, i = [], None, 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            break               # the agent's arguments: ignored in M2
        if a == "--full":
            i += 1
        elif a == "--scope" and i + 1 < len(argv):
            scope, i = argv[i + 1], i + 2
        elif a == "--part" and i + 3 < len(argv):
            w, _, mx = argv[i + 3].partition(":")
            parts.append((argv[i + 1], argv[i + 2], (float(w), float(mx) if mx else None)))
            i += 4
        else:
            raise RuntimeError(f"run_checks.py: bad argument {a!r}")
    verbose = not QUIET and os.environ.get("CHECK_VERBOSE", "") not in ("", "0")
    return parts, scope, verbose, os.environ.get("CHECK_RULES", "").strip()


def plan_parts(parts, spec):
    """-> [(script, rules_arg, ids, weight)] for the parts that have something selected, and every id covered."""
    sel = lib.parse_rule_spec(spec)
    plan, covered = [], []
    for script, selection, weight in parts:
        ids = [rid for rid, _ in lib.expand_rules(selection)]
        covered += [r for r in ids if r not in covered]
        if sel is None:
            plan.append((script, selection, ids, weight))
        else:
            chosen = [r for r in ids if sel(r)]
            if chosen:
                plan.append((script, lib._compress(chosen), chosen, weight))
    return plan, covered


def ensure_cluster():
    """None if the 3 nodes answer /api/health (after a restart if needed and allowed), else the down ports."""
    down = lib._down_nodes()
    can_restart = not os.environ.get("CHECK_NO_RESTART") and (
        sys.platform.startswith("linux") or os.environ.get("CHECK_RESTART_ANY_OS"))
    if can_restart and (down or lib._stale_file()):
        quiet = contextlib.redirect_stdout(io.StringIO()) if QUIET else contextlib.nullcontext()
        with quiet:
            lib._run_restart(timeout=max(3.0, min(20.0, END - time.monotonic() - 6)))  # 6 s: re-probe + the parts
        down = lib._down_nodes()
    return ",".join(str(lib.PORT_BASE + i) for i in down) if down else None


RANK = {"pass": 0, "skip": 1, "fail": 2}


def merge(into, statuses):
    """Per-rule merge: a rule reported by several checks counts once (FAIL wins, then SKIP, then PASS)."""
    for rid, st in statuses.items():
        if st in RANK and RANK[st] >= RANK.get(into.get(rid), -1):
            into[rid] = st


def run_part(script, rules, ids, deadline, scope, verbose, fail_left):
    """Run one check; pass its lines through. -> {rule id: pass|fail|skip}."""
    fd, status_file = tempfile.mkstemp(prefix="check_status_", suffix=".json")
    os.close(fd)
    env = dict(os.environ, CHECK_DEADLINE=f"{deadline:.1f}", CHECK_NO_RESTART="1", PYTHONUNBUFFERED="1",
               PYTHONDONTWRITEBYTECODE="1", CHECK_MAX_FAIL_LINES=str(max(1, fail_left)), CHECK_STATUS_FILE=status_file)
    env.pop("CHECK_RULES", None)
    if scope is None:
        env.pop("CHECK_SCOPE", None)
    else:
        env["CHECK_SCOPE"] = scope
    if verbose:
        env["CHECK_VERBOSE"] = "1"
    else:
        env.pop("CHECK_VERBOSE", None)
    args = [sys.executable, script, "--rules", rules] + (["-v"] if verbose else [])
    name = os.path.basename(script)
    try:
        return _run(args, env, name, ids, deadline, status_file)
    finally:
        try:
            os.unlink(status_file)
        except OSError:
            pass


def _run(args, env, name, ids, deadline, status_file):
    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
    except OSError as e:
        note(f"FAIL CHECK {name} could not start: {e}")
        return {f"CHECK {name}": "fail"}
    res, other = [None], []

    def reader():
        for raw in p.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if RESULT_RE.match(line):
                res[0] = line
                continue
            if not line.strip() or line.startswith(("SKIP RULES ", "HINT ")):   # HINT lines name -v/--rules: never shown
                continue
            if line.startswith(("FAIL ", "SKIP ")):
                note(line)
            elif line.startswith(("PASS ", "CHECK ", "cluster ", "restart.sh")):
                out(line)
            else:                       # e.g. a traceback before the check's reporter started: keep the last lines
                other.append(line)
                del other[:-3]
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:   # safety net only: the part stops itself at its deadline
        p.wait(timeout=max(0.5, min(deadline + PART_OVERHEAD + 1.0, END + 0.5 - time.monotonic())))
    except subprocess.TimeoutExpired:   # the part ignored its deadline: stop it, its rules count as skipped
        p.kill()
        p.wait()
        t.join(1)
        note(f"SKIP {lib._compress(ids)[:110]} ({len(ids)} rules): {name} stopped at its {deadline:.0f}s share of the time budget")
        return {rid: "skip" for rid in ids}
    t.join(2)
    try:
        with open(status_file) as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        st = None
    if res[0] is None or not isinstance(st, dict):
        for line in other:
            out(f"  {line}")
        note(f"FAIL CHECK {name} stopped without a RESULT line (exit code {p.returncode})")
        return {f"CHECK {name}": "fail"}
    return st


def finish(status):
    path = os.environ.get("CHECK_RESULT_FILE")
    if path:
        try:
            with open(path, "w") as fh:
                json.dump({"status": status, "detail": {k: f"{v[0]} {v[1]}" for k, v in DETAIL.items()}}, fh)
        except OSError:
            pass
    v = list(status.values())
    p, f, s = v.count("pass"), v.count("fail"), v.count("skip")
    out(f"RESULT: {p} passed, {f} failed, {s} skipped in {elapsed():.1f}s")
    return 0 if f == 0 and s == 0 else 1


def main():
    parts, scope, verbose, spec = parse_args(sys.argv[1:])
    plan, covered = plan_parts(parts, spec)
    if not plan:
        out(f"SKIP RULES selection '{spec}' matched no rule of this check (it covers {_cmp(covered)}): nothing tested")
        return finish({"RULES": "skip"})
    down = ensure_cluster()
    if down:
        note(f"FAIL M0 cluster not answering /api/health on {down} (see {lib.START_LOG} and /tmp/huddle-node<n>.log)")
        return finish({"M0": "fail"})
    status = {}
    late = []
    for k, (script, rules, ids, weight) in enumerate(plan):
        left = END - time.monotonic()
        share = left * weight[0] / sum(w[0] for _, _, _, w in plan[k:])
        deadline = share - PART_OVERHEAD
        if weight[1] is not None:
            deadline = min(deadline, weight[1])
        if deadline < MIN_PART:
            late += [r for r in ids if r not in late]
            continue
        st = run_part(script, rules, ids, deadline, scope, verbose, MAX_FAIL - FAILS_PRINTED[0])
        st.pop("RULES", None)
        merge(status, st)
    if late:
        note(f"SKIP {lib._compress(late)[:110]} ({len(late)} rules): time budget used up (restart + earlier parts)")
        merge(status, {rid: "skip" for rid in late})
    hidden = [r for r, st in status.items() if st == "fail" and r not in SHOWN and not r.startswith("CHECK")]
    if hidden:
        out(f"MORE FAIL {len(hidden)} more failing rules: {_cmp(hidden)}"[:200])
    return finish(status)


if __name__ == "__main__":
    try:
        code = main()
    except BaseException as e:  # noqa: BLE001  (never a traceback on the agent's screen)
        if isinstance(e, KeyboardInterrupt):
            raise
        out(f"FAIL CHECK run_checks.py crashed: {type(e).__name__}: {e}")
        out(f"RESULT: 0 passed, 1 failed, 0 skipped in {elapsed():.1f}s")
        code = 1
    sys.exit(code)

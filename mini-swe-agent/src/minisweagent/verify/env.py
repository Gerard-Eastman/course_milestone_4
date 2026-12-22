"""Verification-in-the-loop: checks that the harness runs by itself and the agent cannot skip.

`VerifyingEnvironment` wraps the agent's environment. The agent still only has its bash action;
the harness adds four behaviours around it:

1. Submit gate. When the agent submits, the harness stops the cluster, parks everything the
   grader's copy of /app would lack, boots /app/start.sh on that clean state, runs the contract
   probes (including the destructive ones) and the dependency check, then restores the agent's
   state. A failing submit is refused with a short list of failures (enforce mode).
2. Regression alarm. After the agent restarts its cluster, a fast probe set is re-run; only
   probes that passed on an earlier run and fail now are reported.
3. One audit. When 65% of the time or cost budget is used and no gate has run yet, the full
   non-destructive probe set is run once on the live cluster.
4. Status line. Each observation carries the time and cost used, which only the harness knows.

Milestone 4 (gate_persist, check_every_minutes) closes three holes found in the milestone 3 runs:
- the gate has no fixed number of refusals (most runs ended at the cap with two thirds of the budget left);
- the harness tests the running cluster every few minutes by itself, so a run that never submits is
  still tested and the memory's ledger has results long before the first submit;
- the harness owns the end of the run: when the cost limit ends the run, or the time is nearly up, it
  runs a last check itself, so the checkpoints can ship the best checked code whatever ended the run.

Modes: "off" (this class is not used), "observe" (the gate runs silently at submit and is only
logged; nothing is shown and nothing is refused), "enforce" (all four behaviours).
Every hook fails open: an internal error is logged and the agent's action proceeds as usual.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from minisweagent.exceptions import Submitted
from minisweagent.verify import cluster, speccheck

HERE = Path(__file__).parent
WORK = Path("/tmp/harness")
TIME_LIMIT = 3000  # task.toml agent timeout; /app/timer.sh counts down from the same number
GATE_MIN_SECONDS = 270  # below this the gate is skipped: a replay could be cut off by the timeout
REFUSE_MIN_SECONDS = 360  # a refusal must leave the agent time to act on it
REFUSE_MIN_COST = 0.45
BASE_REFUSALS = 2  # always allowed; further ones only while the number of passing probes grows
MAX_REFUSALS = 5
# gate_persist (milestone 4): no fixed cap. Refusals go on while the budget allows and the checks still
# improve; two checks in a row without a new best number of passing probes end them.
PERSIST_MAX_REFUSALS = 15
PERSIST_STALL_LIMIT = 3  # one drop is rolled back and retried (checkpoints, rollback_retry) before the gate gives way
FORCE_FINISH_SECONDS = 330  # gate_persist: this close to the timeout the harness runs the last check itself and ends the run
LIVE_CHECK_MIN_LEFT = 420  # no live check this close to the end
# A live check is also due after this share of the cost budget was spent since the last harness check. On a fast
# platform the budget, not the clock, ends a run (on AWS Bedrock the agent takes about 12 steps a minute and
# spends $3 in a quarter of an hour), and a check every 6 minutes alone would come only once or twice.
LIVE_CHECK_COST_SHARE = 0.10
# gate_persist, milestone 4: with every probe passing, the gate also runs the final checks the spec brings along
# (verify/speccheck.py) and refuses the submit while they fail, as long as this much time and budget is left.
SPEC_DIR = Path("/spec")
SPEC_MIN_SECONDS = 600
SPEC_MIN_COST = 0.60
SPEC_MAX_REFUSALS = 6
SPEC_STALL_LIMIT = 2  # submits in a row that pass no more spec rules than the best one before
SPEC_PHASE_SECONDS = 150  # all spec checks of one gate together
SPEC_SHOWN = 10
SECURITY_AREA = "Access control"  # probes that only run with security_checks (milestone 4)
BOOT_WAIT = 30
SHOWN_LINES = 8
ALARM_MIN_INTERVAL = 45
AUDIT_FRACTION = 0.65
PROBE_PYTHON = "/opt/test-venv/bin/python"  # ships with the task image; has a websockets client


class VerifyingEnvironment:
    def __init__(self, inner, agent, mode: str):
        self.inner, self.agent, self.mode = inner, agent, mode
        self.step = 0
        self.refusals = 0
        self.persist = bool(getattr(agent.config, "gate_persist", False))
        self.security = bool(getattr(agent.config, "security_checks", False))
        self.best_pass = -1  # most probes passed by any harness check so far
        self.stall = 0  # harness checks in a row that set no new best
        self.spec_refusals = 0  # submits refused only because checks in /spec still failed
        self.spec_best = -1  # most spec rules passed at a gate so far
        self.spec_stall = 0
        self.spec_scripts: list | None = None  # the final checks in /spec, chosen once
        self.check_every = 60 * float(getattr(agent.config, "check_every_minutes", 0) or 0)  # 0: only the one audit
        self.last_check_at = 0.0  # elapsed seconds at the last harness check of any kind
        self.last_check_cost = 0.0  # the run's cost at that check
        self.live_checks = 0
        self.finishing = False
        self.command = ""  # the command of the current step
        self.seen_pids: frozenset = frozenset()
        self.restart_cmd: dict | None = None  # the agent's last command after which all three nodes were up with new processes
        self.gates: list[dict] = []
        # every harness check in order (submit gates and live checks), for the memory's ledger:
        # {"kind": "gate"|"live", "label", "passed": [{id, area}], "fails": [...], "skipped": [...]}
        self.reports: list[dict] = []
        self.events: list[dict] = []
        self.live_pass: dict[str, int] = {}  # probe id -> last step at which it passed on the live cluster
        self.shown: Counter = Counter()
        self.last_pids: frozenset[int] = frozenset()
        self.last_alarm = 0.0
        self.last_check_step: int | None = None
        self.audit_done = False
        self.cluster_proc = None  # the start.sh the harness launched after its last gate
        self.started = time.time()
        # the judge is read once at start-up, so later edits to the installed files have no effect
        self.sources = {name: (HERE / name).read_text() for name in ("probes.py", "deps.py")}
        self.base_dists = WORK / "base_dists.json"
        self._guard(self._snapshot_base)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    # ------------------------------------------------------------------ entry point
    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        self.step += 1
        if self.persist and self.mode == "enforce" and not self.finishing and TIME_LIMIT - self._elapsed() < FORCE_FINISH_SECONDS:
            self._time_is_up()  # raises Submitted
        self.command = action.get("command", "") if isinstance(action, dict) else ""
        try:
            out = self.inner.execute(action, cwd, timeout=timeout)
        except Submitted as submitted:
            try:
                refusal = self._on_submit(submitted)
            except Exception as e:  # noqa: BLE001  fail open: a harness bug must never block a submit
                self._event("gate_error", error=repr(e))
                raise submitted from None
            if refusal is None:
                raise
            return refusal
        if self.mode == "enforce":
            before = self.live_checks
            notes = self._guard(self._after_step) or []
            out["harness"] = "\n".join([*notes, self._status_line()])
            if self.live_checks > before:  # the compaction keeps the newest check report in full
                out.setdefault("extra", {})["harness_event"] = "harness_check"
        return out

    def serialize(self) -> dict:
        data = self.inner.serialize()
        data.setdefault("info", {})["verify"] = {"mode": self.mode, "refusals": self.refusals, "spec_refusals": self.spec_refusals, "gates": self.gates,
                                                  "live_checks": self.live_checks, "events": len(self.events)}
        return data

    # ------------------------------------------------------------------ small helpers
    def _guard(self, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            self._event("hook_error", hook=getattr(fn, "__name__", "?"), error=repr(e))
            return None

    def _event(self, kind: str, **data) -> None:
        event = {"event": kind, "step": self.step, "elapsed": round(self._elapsed()), "cost": round(self.agent.cost, 4), **data}
        self.events.append(event)
        out = getattr(self.agent.config, "output_path", None)
        try:
            with (Path(out).parent if out else WORK).joinpath("verify_events.jsonl").open("a") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _elapsed(self) -> float:
        age = cluster.container_age()
        return age if age is not None else time.time() - self.started

    def _cost_left(self) -> float:
        limit = self.agent.config.cost_limit
        return limit - self.agent.cost if limit > 0 else float("inf")

    def _status_line(self) -> str:
        line = f"[harness] time {self._elapsed() / 60:.0f}/{TIME_LIMIT // 60} min"
        if (limit := self.agent.config.cost_limit) > 0:
            line += f" | cost ${self.agent.cost:.2f}/${limit:.2f}"
        if self.last_check_step is not None:
            line += f" | harness last tested the cluster at step {self.last_check_step}"
        return line

    def _env(self) -> dict[str, str]:
        return os.environ | getattr(self.inner.config, "env", {})

    def _script(self, name: str) -> Path:
        WORK.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(suffix=".py", dir=WORK)
        os.write(fd, self.sources[name].encode())
        os.close(fd)
        return Path(path)

    def _probes(self, tier: str, deadline: float, only: list[str] | None = None) -> list[dict]:
        script, out = self._script("probes.py"), WORK / f"probes-{self.step}-{time.time():.0f}.json"
        python = PROBE_PYTHON if Path(PROBE_PYTHON).exists() else sys.executable
        cmd = [python, str(script), "--tier", tier, "--deadline", str(deadline), "--out", str(out)]
        if not self.security:
            cmd += ["--skip-areas", SECURITY_AREA]
        try:
            subprocess.run(cmd + (["--only", ",".join(only)] if only else []), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=deadline + 100)
            return sorted(json.loads(out.read_text())["results"], key=lambda r: r["order"])
        finally:
            script.unlink(missing_ok=True)

    def _app_python(self) -> str | None:
        if (cluster.APP / "venv").exists() or (cluster.APP / ".venv").exists():
            return None  # the app brings its own interpreter; the clean boot covers that case
        return shutil.which("python3", path=self._env().get("PATH"))

    def _snapshot_base(self) -> None:
        if not self.base_dists.exists() and (python := self._app_python()):
            script = self._script("deps.py")
            subprocess.run([python, str(script), "--snapshot", str(self.base_dists)], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            script.unlink(missing_ok=True)

    def _deps(self) -> list[dict]:
        if not (python := self._app_python()):
            return []
        script = self._script("deps.py")
        try:
            r = subprocess.run([python, str(script), "--check", "--base", str(self.base_dists)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            return json.loads(r.stdout)["fails"]
        finally:
            script.unlink(missing_ok=True)

    @staticmethod
    def _failures(results: list[dict]) -> list[dict]:
        """Failed probes, plus what kept other probes from running: a failed setup request or a cluster too slow to finish."""
        fails, seen = [], set()
        for r in results:
            if r["status"] == "fail":
                fails.append(r)
            elif r["status"] == "skip" and r["msg"] not in seen:
                seen.add(r["msg"])
                if r["msg"].startswith("setup step failed"):
                    fails.append({**r, "msg": f"could not run: {r['msg']}"})
                elif "time limit" in r["msg"] and "slow" not in seen:
                    seen.add("slow")
                    fails.append({**r, "id": "speed", "area": "Performance", "msg": "the cluster answered too slowly for the probes to finish (requests hang or take seconds); every request must return promptly."})
        return fails

    def _lines(self, fails: list[dict]) -> list[str]:
        """At most SHOWN_LINES failure lines; items already shown twice give way to ones not shown yet."""
        order = sorted(range(len(fails)), key=lambda i: (self.shown[fails[i]["id"]] >= 2, i))
        picked = [fails[i] for i in sorted(order[:SHOWN_LINES])]
        for f in picked:
            self.shown[f["id"]] += 1
        lines = [f"FAIL {f['id']} [{f['area']}] {f['msg']}"[:330] for f in picked]
        rest = Counter(f["area"] for f in fails if f not in picked)
        if rest:
            lines.append(f"+{sum(rest.values())} more failing in: " + ", ".join(f"{a} ({n})" for a, n in rest.items()))
        return lines

    # ------------------------------------------------------------------ 1. submit gate
    def _on_submit(self, submitted: Submitted) -> dict | None:
        """Return a refusal observation, or None to accept the submit."""
        time_left = TIME_LIMIT - self._elapsed()
        fp = cluster.fingerprint()
        last = self.gates[-1] if self.gates else None
        # the code was already checked: by the last check, or (after a rollback) by an earlier one
        same = last if last and last["fingerprint"] == fp else next((g for g in reversed(self.gates) if g["fingerprint"] == fp), None) if self.persist else None
        outside_app = same and any(f["id"].startswith("deps.") for f in same["fails"])  # fixable without touching /app sources
        if same and same.get("refused") and not outside_app:
            if self.mode == "enforce" and not self.finishing and self.refusals < BASE_REFUSALS and time_left >= REFUSE_MIN_SECONDS and self._cost_left() >= REFUSE_MIN_COST:
                self.refusals += 1
                self._event("submit_refused", reason="unchanged", refusals=self.refusals)
                left = same["n_fail"] or sum((same.get("spec") or {}).get(k, 0) for k in ("n_fail", "n_skip"))
                text = f"SUBMIT NOT ACCEPTED. /app has not changed since harness check {same['gate']}, so the same {left} failures remain. Fix at least the first failures listed in that check, then run the submit command again."
                return {"output": text, "returncode": 1, "exception_info": "", "extra": {"harness_event": "submit_refused"}}
            return self._accept(submitted, f"unchanged since refused check {same['gate']}")
        if time_left < GATE_MIN_SECONDS:
            return self._accept(submitted, "not checked: too little time left for a clean replay")
        gate = self._run_gate(fp)
        progress = last is None or gate["n_pass"] > last["n_pass"]
        gate["best_before"] = self.best_pass  # most probes passed by an earlier check (-1: none); a lower n_pass is a drop
        self.stall = 0 if gate["n_pass"] > self.best_pass or (gate.get("spec") and not gate["n_fail"]) else self.stall + 1
        self.best_pass = max(self.best_pass, gate["n_pass"])
        if self.persist:
            more = self.stall < PERSIST_STALL_LIMIT and self.refusals < PERSIST_MAX_REFUSALS
        else:
            more = progress and self.refusals < MAX_REFUSALS
        refuse = (
            self.mode == "enforce"
            and gate["n_fail"] > 0
            and (self.refusals < BASE_REFUSALS or more)
            and not self.finishing
            and TIME_LIMIT - self._elapsed() >= REFUSE_MIN_SECONDS
            and self._cost_left() >= REFUSE_MIN_COST
        )
        spec, spec_refuse = gate.get("spec"), False
        if spec and not gate["n_fail"]:  # every probe passes: the spec's own final checks decide
            self.spec_stall = 0 if spec["n_pass"] > self.spec_best else self.spec_stall + 1
            self.spec_best = max(self.spec_best, spec["n_pass"])
            spec_refuse = spec["n_fail"] + spec["n_skip"] > 0 and self._spec_due()
        gate["refused"] = refuse or spec_refuse
        self._record_gate(gate)
        self._event("gate", **{k: v for k, v in gate.items() if k not in ("fails", "passed", "skipped")}, fails=[f["id"] for f in gate["fails"]])
        self.last_check_step = self.step
        if not refuse and not spec_refuse:
            return self._accept(submitted, f"checked: {gate['n_pass']} passed, {gate['n_fail']} failed" + (f"; spec checks: {spec['n_pass']} passed, {spec['n_fail']} failed" if spec else ""))
        state = "Your data is back in place and the harness started /app/start.sh again" + (
            f" (PID {gate['pid']}, output: /tmp/harness/start.log)" + ("." if gate["restarted"] else "; it does not answer /api/health on all three nodes yet.")
            if gate["pid"]
            else ", but it could not be executed."
        )
        if spec_refuse:
            self.spec_refusals += 1
            failing = [c for c in spec["checks"] if c["n_fail"] + c["n_skip"]]
            text = "\n".join(
                [
                    f"SUBMIT NOT ACCEPTED (harness check {len(self.gates)}). All {gate['n_pass']} contract probes pass on a clean /app. The harness then ran the final checks in /spec on the same clean cluster: "
                    f"{spec['n_pass']} rules passed, {spec['n_fail']} failed" + (f", {spec['n_skip']} skipped" if spec["n_skip"] else "")
                    + f". You have {(TIME_LIMIT - self._elapsed()) / 60:.0f} minutes and ${self._cost_left():.2f} left, so the run is not over.",
                    *[f"  bash /spec/{c['name']}: {c['n_pass']} passed, {c['n_fail']} failed" + (f", {c['n_skip']} skipped" if c["n_skip"] else "") for c in failing],
                    *speccheck.shown_lines(spec, SPEC_SHOWN),
                    f"{state} PIDs you saved before are gone. Run a failing check yourself to see all of its failures, fix them, the first ones first, then run the submit command again. "
                    "Every submit tests the probes again, so do not break what passes.",
                ]
            )
            return {"output": text, "returncode": 1, "exception_info": "", "extra": {"harness_event": "submit_refused", "gate": gate["gate"], "spec": True}}
        self.refusals += 1
        text = "\n".join(
            [
                f"SUBMIT NOT ACCEPTED (harness check {len(self.gates)}). The harness stopped your cluster, ran /app/start.sh on a clean copy of /app (empty /app/data, as the grader starts it) and tested the API contract: {gate['n_pass']} probes passed, {gate['n_fail']} failed"
                + (f", {gate['n_skip']} could not run because an earlier step failed." if gate["n_skip"] else "."),
                *self._lines(gate["fails"]),
                f"{state} PIDs you saved before are gone. Fix the failures, the first ones first, then run the submit command again.",
            ]
        )
        return {"output": text, "returncode": 1, "exception_info": "", "extra": {"harness_event": "submit_refused", "gate": gate["gate"]}}

    def _spec_due(self) -> bool:
        """Is a refusal over failing /spec checks still possible? If not, the checks are not even run."""
        if not (self.persist and self.mode == "enforce") or self.finishing:
            return False
        if self.spec_refusals >= SPEC_MAX_REFUSALS or self.spec_stall >= SPEC_STALL_LIMIT:
            return False
        if TIME_LIMIT - self._elapsed() < SPEC_MIN_SECONDS or self._cost_left() < SPEC_MIN_COST:
            return False
        if self.spec_scripts is None:
            self.spec_scripts = self._guard(lambda: speccheck.select(SPEC_DIR)) or []
        return bool(self.spec_scripts)

    def _spec_checks(self) -> dict | None:
        t0, done = time.time(), []
        for script in self.spec_scripts or []:
            if time.time() - t0 > SPEC_PHASE_SECONDS - 30:
                break
            done.append(speccheck.run(script, self._env()))
        return speccheck.merge(done) if done else None

    def _record_gate(self, gate: dict) -> None:
        self.gates.append(gate)
        self.reports.append({"kind": "gate", "label": f"harness check {gate['gate']}", "passed": gate["passed"], "fails": gate["fails"], "skipped": gate["skipped"]})
        self.last_check_at, self.last_check_cost = self._elapsed(), self.agent.cost

    # ------------------------------------------------------------------ the end of the run (gate_persist)
    def _time_is_up(self) -> None:
        """The timeout is close and the agent has not submitted: run the last check and end the run cleanly,
        so the run is not killed in the middle of an edit and the best checked code can be shipped."""
        self.finishing = True
        self._event("time_guard", time_left=round(TIME_LIMIT - self._elapsed()))
        text = "The harness ended the run: the time limit is reached."
        submitted = Submitted({"role": "exit", "content": text, "extra": {"exit_status": "Submitted", "submission": "", "ended_by": "harness_time_guard"}})
        try:
            self._on_submit(submitted)  # cannot refuse any more: too little time is left
        except Exception as e:  # noqa: BLE001
            self._event("gate_error", error=repr(e))
        raise submitted

    def finish(self, status: str) -> None:
        """The run ended without an accepted submit (cost limit, format errors, ...). Check the final /app once
        more, if it was not checked yet and the time allows, so the checkpoints can compare it with the best."""
        if not self.persist or self.finishing:
            return
        self.finishing = True

        def last_check():
            fp = cluster.fingerprint()
            time_left = TIME_LIMIT - self._elapsed()
            if any(g["fingerprint"] == fp for g in self.gates):
                return self._event("final_check", ran=False, why="this code was already checked", status=status)
            if time_left < GATE_MIN_SECONDS:
                return self._event("final_check", ran=False, why="too little time left", status=status)
            gate = self._run_gate(fp)
            gate["refused"], gate["final"], gate["best_before"] = False, True, self.best_pass
            self._record_gate(gate)
            self._event("final_check", ran=True, status=status, **{k: v for k, v in gate.items() if k not in ("fails", "passed", "skipped")}, fails=[f["id"] for f in gate["fails"]])

        self._guard(last_check)

    def restart_cluster(self) -> bool:
        """Stop the cluster and start /app/start.sh again (used after the checkpoints rolled the code back)."""
        cluster.kill_group(self.cluster_proc)
        cluster.stop_cluster()
        self.cluster_proc = cluster.start_cluster(self._env(), WORK / "start.log")
        ok = len(cluster.wait_healthy(15, self.cluster_proc)) == len(cluster.NODE_PORTS)
        self.last_pids = cluster.node_pids()
        self.last_alarm = time.time()
        self._event("restart", healthy=ok)
        return ok

    def _accept(self, submitted: Submitted, how: str) -> None:
        self._event("submit_accepted", how=how, refusals=self.refusals)
        if submitted.messages:
            submitted.messages[0].setdefault("extra", {})["verify"] = {"mode": self.mode, "verified": how, "refusals": self.refusals}
        return None

    def _run_gate(self, fp: str) -> dict:
        t0 = time.time()
        n = len(self.gates) + 1
        fails: list[dict] = []
        results: list[dict] = []
        restarted, proc, spec = False, None, None
        if not (cluster.APP / "start.sh").is_file():
            fails.append({"id": "boot.start_sh", "area": "Boot", "msg": "/app/start.sh does not exist; the verifier launches the service by executing it."})
        elif cluster.kill_group(self.cluster_proc) or not cluster.stop_cluster():
            raise RuntimeError("could not free the cluster ports")
        else:
            if not os.access(cluster.APP / "start.sh", os.X_OK):
                fails.append({"id": "boot.executable", "area": "Boot", "msg": "/app/start.sh is not executable (chmod +x /app/start.sh); the verifier launches the service by executing it."})
            moved = cluster.move_aside(f"gate-{n}")
            try:
                log = WORK / f"replay-{n}.log"
                proc = cluster.start_cluster(self._env(), log)
                up = cluster.wait_healthy(BOOT_WAIT, proc)
                if len(up) < len(cluster.NODE_PORTS):
                    down = " ".join(f":{p}" for p in cluster.NODE_PORTS if p not in up)
                    fails.append({"id": "boot.health", "area": "Boot", "msg": f"after /app/start.sh on a clean /app (empty /app/data), GET /api/health did not return 200 {{\"status\":\"ok\"}} on {down} within {BOOT_WAIT} s. Last output of start.sh: {cluster.tail(log) or '(none)'}"})
                fails += self._guard(self._deps) or []
                if up:
                    results = self._probes("gate", 60 if self.security else 45)
                    retry = [r["id"] for r in results if r["status"] == "fail"]
                    if retry and time.time() - t0 < 75:  # a failure must repeat before it counts
                        again = {r["id"]: r for r in self._probes("gate", 30, retry)}
                        for r in results:
                            if r["id"] in again and again[r["id"]]["status"] == "pass":
                                r["status"], r["msg"] = "flaky", ""
                    fails += self._failures(results)
                    if proc is not None and proc.poll() is not None:
                        fails.insert(0, {"id": "boot.foreground", "area": "Boot", "msg": f"/app/start.sh exited (code {proc.returncode}) while the cluster was still being tested; it must stay in the foreground and keep the cluster alive."})
                    if not fails and self._spec_due():
                        spec = self._guard(self._spec_checks)
            finally:
                cluster.kill_group(proc)  # it may own no port (crash loop, still installing) and would outlive the gate
                cluster.stop_cluster()
                cluster.restore(moved)
                self.cluster_proc = cluster.start_cluster(self._env(), WORK / "start.log")
                restarted = len(cluster.wait_healthy(15, self.cluster_proc)) == len(cluster.NODE_PORTS)
                self.last_pids = cluster.node_pids()
        counts = Counter(r["status"] for r in results)
        return {
            "gate": n,
            "spec": spec,
            "step": self.step,
            "fingerprint": fp,
            "seconds": round(time.time() - t0, 1),
            "n_pass": counts["pass"] + counts["flaky"],
            "n_fail": len(fails),
            "n_skip": counts["skip"] - sum(f["status"] == "skip" for f in fails if "status" in f),
            "n_error": counts["error"],
            "restarted": restarted,
            "pid": self.cluster_proc.pid if self.cluster_proc else None,
            "fails": [{"id": f["id"], "area": f["area"], "msg": f["msg"]} for f in fails],
            # per-probe outcome for the memory's ledger (memory_auto); the gate itself does not use these
            "passed": [{"id": r["id"], "area": r["area"]} for r in results if r["status"] in ("pass", "flaky")],
            "skipped": [{"id": r["id"], "area": r["area"]} for r in results if r["status"] == "skip"],
        }

    # ------------------------------------------------------------------ 2. regression alarm, 3. audit
    def _note_restart(self) -> None:
        """Workflow memory: keep the command that last (re)started the cluster successfully, for the <memory> block."""
        pids = cluster.node_pids()
        if pids and pids != self.seen_pids and 0 < len(self.command) <= 400 and len(cluster.healthy_ports(0.7)) == len(cluster.NODE_PORTS):
            self.restart_cmd = {"step": self.step, "command": self.command}
        self.seen_pids = pids

    def _after_step(self) -> list[str]:
        notes = []
        self._guard(self._note_restart)
        used = max(self._elapsed() / TIME_LIMIT, self.agent.cost / self.agent.config.cost_limit if self.agent.config.cost_limit > 0 else 0)
        if self.check_every:
            limit = self.agent.config.cost_limit
            by_time = self._elapsed() - self.last_check_at >= self.check_every
            by_cost = limit > 0 and self.agent.cost - self.last_check_cost >= LIVE_CHECK_COST_SHARE * limit and self._cost_left() >= REFUSE_MIN_COST
            due = (by_time or by_cost) and TIME_LIMIT - self._elapsed() >= LIVE_CHECK_MIN_LEFT
            if due and len(cluster.healthy_ports(0.7)) == len(cluster.NODE_PORTS):
                notes += self._live_check()
                self.last_pids, self.last_alarm = cluster.node_pids(), time.time()  # the check covers the regression alarm
        elif not self.audit_done and not self.gates and used >= AUDIT_FRACTION:
            self.audit_done = True
            notes += self._audit()
        pids = cluster.node_pids()
        if pids and pids != self.last_pids and time.time() - self.last_alarm >= ALARM_MIN_INTERVAL and len(cluster.healthy_ports(0.7)) == len(cluster.NODE_PORTS):
            self.last_pids, self.last_alarm = pids, time.time()
            notes += self._alarm()
        return notes

    def _record_live(self, results: list[dict]) -> None:
        for r in results:
            if r["status"] == "pass":
                self.live_pass[r["id"]] = self.step
        self.last_check_step = self.step

    def _alarm(self) -> list[str]:
        results = self._probes("fast", 10)
        broken = [r for r in results if r["status"] in ("fail", "skip") and r["id"] in self.live_pass and "time limit" not in r["msg"]]
        if broken:  # a regression must repeat, a few seconds later, before it is reported
            time.sleep(4)
            again = {r["id"]: r for r in self._probes("fast", 8, [r["id"] for r in broken])}
            broken = [r for r in broken if again.get(r["id"], r)["status"] in ("fail", "skip") and "time limit" not in again.get(r["id"], r)["msg"]]
        counts = Counter(r["status"] for r in results)
        self._event("alarm", n_pass=counts["pass"], n_fail=counts["fail"], n_skip=counts["skip"], regressions=[r["id"] for r in broken])
        failing = [r for r in broken if r["status"] == "fail"] or broken[:1]  # a skip is a consequence of a failed setup step
        report = [r for r in failing if self.shown[("reg", r["id"])] < 3][:4]
        lines = []
        for r in report:
            self.shown[("reg", r["id"])] += 1
            lines.append(f"- {r['id']} [{r['area']}] passed at step {self.live_pass[r['id']]}, now: {r['msg']}"[:300])
        self._record_live(results)
        if not lines:
            return []
        if len(broken) > len(report):
            lines.append(f"- {len(broken) - len(report)} more checks that passed earlier fail or cannot run now.")
        return ["REGRESSION: the harness re-tested the cluster after your restart. Checks that passed earlier fail now:", *lines]

    def _live_check(self) -> list[str]:
        """Test the running cluster with the non-destructive probes; the harness decides when (check_every_minutes)."""
        self.live_checks += 1
        self.last_check_at, self.last_check_cost = self._elapsed(), self.agent.cost
        results = self._probes("audit", 32 if self.security else 25)
        self.last_check_at = self._elapsed()
        fails = (self._guard(self._deps) or []) + self._failures(results)
        counts = Counter(r["status"] for r in results)
        self._record_live(results)
        self.reports.append({
            "kind": "live", "label": f"the harness check at step {self.step}",
            "passed": [{"id": r["id"], "area": r["area"]} for r in results if r["status"] == "pass"],
            "fails": [{"id": f["id"], "area": f["area"], "msg": f["msg"]} for f in fails],
            "skipped": [{"id": r["id"], "area": r["area"]} for r in results if r["status"] == "skip"],
        })
        self._event("live_check", number=self.live_checks, n_pass=counts["pass"], n_fail=len(fails), n_skip=counts["skip"], fails=[f["id"] for f in fails])
        head = "HARNESS CHECK (the harness tests your running cluster by itself, every few minutes and every tenth of the budget; you did not ask for it)."
        if not fails:
            return [f"{head} All {counts['pass']} contract probes pass. The submit gate runs them again on a clean /app, plus the kill tests."]
        return [
            f"{head} Contract probes: {counts['pass']} passed, {len(fails)} failed.",
            *self._lines(fails),
            "The submit gate runs the same probes on a clean /app, and a failing submit is not accepted. Fix these now.",
        ]

    def _audit(self) -> list[str]:
        head = f"HARNESS AUDIT (runs once, {AUDIT_FRACTION:.0%} of the time or cost budget is used)."
        if not cluster.healthy_ports(1.0):
            self._event("audit", running=False)
            return [f"{head} Nothing answers GET /api/health on 127.0.0.1:8000-8002, so the cluster is not running. When you submit, the harness starts /app/start.sh on a clean /app and tests the API contract; a failing submit is not accepted."]
        results = self._probes("audit", 25)
        fails = (self._guard(self._deps) or []) + self._failures(results)
        counts = Counter(r["status"] for r in results)
        self._event("audit", running=True, n_pass=counts["pass"], n_fail=len(fails), n_skip=counts["skip"], fails=[f["id"] for f in fails])
        self._record_live(results)
        if not fails:
            return [f"{head} All {counts['pass']} contract probes pass on the running cluster."]
        return [
            f"{head} Contract probes on the running cluster: {counts['pass']} passed, {len(fails)} failed.",
            *self._lines(fails),
            "If /spec lists its steps in an order, parts you have not reached yet are expected to fail here: finish the current step, "
            "go on with the next step in that order, and fix now only what belongs to a step you already finished.",
            "The same probes run on a clean /app when you submit, and a failing submit is not accepted.",
        ]

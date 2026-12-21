"""Checkpoints with rollback for mini-swe-agent (milestone 3, improvement 3).

After every command, if /app's source files changed, the harness saves a checkpoint of them (data,
venvs, databases and uploads are never copied or touched) and says so in a one-line <checkpoint>
block. The agent can list, diff and restore checkpoints with the `ckpt` command (cli.py), so a
change that broke working code can be undone instead of debugged from scratch.

With the submit gate on (verify_mode "enforce"), every harness check is recorded on the checkpoint
of the code it tested. A check that passes fewer probes than an earlier one gets a hint naming the
better checkpoint. When a submit is accepted after a check that passed fewer probes than an
earlier check, the harness restores the best checked code as the final /app.

Milestone 4 (`agent.rollback_retry`, needs the gate with gate_persist): a drop no longer ends in
"submit accepted, best version shipped". When a refused check passed at least DROP_MIN fewer probes
than the best earlier check, the harness puts the best checked code back at once, restarts the
cluster with it, and answers the submit with a post-mortem instead of the usual failure list: the
probes that passed before and failed in the attempt, the files the attempt changed, and an order to
write down the cause (`mem note "cause: ..."`, kept in the memory block) before trying again in a
different way. The attempt stays available as a checkpoint. At most MAX_ROLLBACKS times per run.
The harness also calls `finish` when the run ends without an accepted submit, so the best checked
code is shipped whatever ended the run.

Switched by `agent.enable_checkpoints` in the prompts yaml. Every hook fails open.
"""

import json
import re
import sys
from pathlib import Path

from minisweagent.checkpoint import store
from minisweagent.exceptions import Submitted
from minisweagent.memory import link_on_path

DROP_MIN = 2  # a check this many probes below the best one is rolled back (one probe can be noise)
MAX_ROLLBACKS = 3
SHOWN_REGRESSIONS = 6
CAUSE_REMINDERS = 2
CAUSE_BLOCKS = 2  # after a rollback, commands that change files are held this many times until the cause is noted
# Commands that write: a heredoc, a redirect into a file, an in-place edit, a file operation, a restore.
WRITES = re.compile(
    r"<<|(?<![0-9&>])>{1,2}\s*(?!\s*/dev/null|&)|\bsed\s+(?:-[a-zA-Z]*i|--in-place)|\btee\b|\b(?:rm|mv|cp|touch|chmod|truncate|patch)\s"
    r"|\bckpt\s+restore\b|\bgit\s+(?:checkout|apply|reset|stash)\b|\bpython3?\s+-c\b"
)

BIN_FILES = {"store.py": Path(__file__).parent / "store.py", "cli.py": Path(__file__).parent / "cli.py",
             "cluster.py": Path(__file__).parent.parent / "verify" / "cluster.py"}


def wrap_checkpoints(env, agent, enabled: bool):
    """Wrap `env` with checkpoints unless they are switched off."""
    return CheckpointEnvironment(env, agent) if enabled else env


class CheckpointEnvironment:
    def __init__(self, inner, agent):
        self.inner, self.agent = inner, agent
        self.step = 0
        self.ready = False
        self.seen_gates = 0
        self.best: dict | None = None  # best harness check so far: {"gate", "n_pass", "n"}
        self.retry = bool(getattr(agent.config, "rollback_retry", False))
        self.has_mem = bool(getattr(agent.config, "enable_memory", False))
        self.rollbacks = 0
        self.cause_due = 0  # reminders left to write down the cause of the rolled-back attempt
        self.cause_blocks = 0  # file-changing commands still to be held until the cause is noted

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        self.step += 1
        if (held := self._hold_for_cause(action)) is not None:
            return held
        if not self.ready:
            self._guard(self._setup)
        try:
            out = self.inner.execute(action, cwd, timeout=timeout)
        except Submitted:
            if self.ready:
                self._guard(self._on_accept)
            raise
        if self.ready and (note := self._guard(lambda: self._after_step(out, action))):
            out["checkpoint"] = note
        return out

    def _hold_for_cause(self, action: dict) -> dict | None:
        """After a rollback the memory is not optional: a command that changes files is not run until the agent
        has written down why the attempt failed. Reading commands run. At most CAUSE_BLOCKS times, so the agent
        cannot get stuck (the same rule as the gate: block, then let through)."""
        command = action.get("command", "")
        if not self.cause_blocks or "mem note" in command or not WRITES.search(command):
            return None
        self.cause_blocks -= 1
        self._event("cause_block", left=self.cause_blocks, command=command[:160])
        text = (
            "NOT RUN. The harness rolled your code back and is waiting for the cause of the failed attempt.\n"
            'First run:  mem note "cause: <one sentence: why the attempt broke the probes listed in the rollback message>"\n'
            "Commands that only read (ckpt diff, cat, grep, ls, curl) run as usual; commands that change files are held until the note exists"
            + (f" (this can happen {self.cause_blocks} more time{'s' if self.cause_blocks != 1 else ''})." if self.cause_blocks else " (the next one will run).")
        )
        return {"output": text, "returncode": 1, "exception_info": "", "extra": {"harness_event": "blocked"}}

    def finish(self, status: str) -> None:
        """The run ended without an accepted submit: let the gate check the final code, then keep the better one."""
        if not getattr(self.agent.config, "gate_persist", False):
            return  # milestone 3 behaviour: only an accepted submit ships the best checked code
        inner_finish = getattr(self.inner, "finish", None)
        if inner_finish is not None:
            self._guard(lambda: inner_finish(status))
        if self.ready:
            self._guard(self._on_accept)

    def serialize(self) -> dict:
        data = self.inner.serialize()
        try:
            data.setdefault("info", {})["checkpoints"] = {"index": store.load(), "best_check": self.best}
        except Exception:  # noqa: BLE001
            pass
        return data

    # ------------------------------------------------------------------ hooks
    def _setup(self) -> None:
        bin_dir = store.HOME / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        for name, src in BIN_FILES.items():
            (bin_dir / name).write_text(src.read_text())
        script = bin_dir / "ckpt"
        script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir / "cli.py"}" "$@"\n')
        script.chmod(0o755)
        self.ready = True
        self._event("setup", on_path=link_on_path(script))

    def _after_step(self, out: dict | None = None, action: dict | None = None) -> str:
        notes = []
        if self.cause_due and action is not None:
            if "mem note" in action.get("command", "") or not self.has_mem:
                self.cause_due = self.cause_blocks = 0
            else:
                self.cause_due -= 1
                notes.append('Reminder: before you change code again, record why the rolled-back attempt failed: mem note "cause: <one sentence>"')
        index = store.load()
        fp = store.fingerprint()
        current = store.by_fingerprint(index, fp)
        if current is None and store.source_files():
            previous = index["checkpoints"][-1] if index["checkpoints"] else None
            current = store.snapshot(self.step, "auto")
            files = store.changed(previous, current)
            shown = ", ".join(files[:4]) + (f" and {len(files) - 4} more" if len(files) > 4 else "")
            undo = f" `ckpt restore {previous['n']}` undoes it;" if previous else ""
            notes.append(f"Checkpoint {current['n']} saved ({shown or 'no file changes'}).{undo} `ckpt list` shows all.")
            self._event("auto", n=current["n"], files=files)
        for gate in self._new_gates():  # a check that ran during this command tested the current code
            notes += self._on_gate(gate, current, out)
        self._copy_index()
        return "\n".join(notes)

    def _on_gate(self, gate: dict, current: dict | None, out: dict | None = None) -> list[str]:
        number = self.seen_gates
        if current is None:
            self._event("gate_unmatched", gate=number)
            return []
        store.mark_gate(current["n"], number, gate["n_pass"])
        notes = []
        if self._should_roll_back(gate, current, out):
            self._roll_back(gate, number, current, out)
        elif self.best and gate["n_pass"] < self.best["n_pass"]:
            notes.append(
                f"Harness check {number} passed {gate['n_pass']} probes, fewer than check {self.best['gate']} "
                f"({self.best['n_pass']}, checkpoint {self.best['n']}). `ckpt diff {self.best['n']} --stat` shows what changed "
                f"since then; `ckpt restore {self.best['n']}` goes back to it."
            )
        # more probes win; with the same probes, more rules of the spec's own checks (when the gate ran them)
        spec_pass = (gate.get("spec") or {}).get("n_pass", -1)
        if self.best is None or (gate["n_pass"], spec_pass) > (self.best["n_pass"], self.best.get("spec_pass", -1)):
            self.best = {"gate": number, "n_pass": gate["n_pass"], "n": current["n"]} | ({"spec_pass": spec_pass} if spec_pass >= 0 else {})
        self._event("gate", gate=number, n_pass=gate["n_pass"], n=current["n"], best=self.best)
        return notes

    def _should_roll_back(self, gate: dict, current: dict, out: dict | None) -> bool:
        return bool(
            self.retry and out is not None and gate.get("refused") and self.best is not None
            and gate["n_pass"] <= self.best["n_pass"] - DROP_MIN
            and self.rollbacks < MAX_ROLLBACKS and self.best["n"] != current["n"]
            and store.find(store.load(), self.best["n"]) is not None
        )

    def _roll_back(self, gate: dict, number: int, attempt: dict, out: dict) -> None:
        """Put the best checked code back, restart the cluster with it and turn the refusal into a post-mortem."""
        best = self.best
        best_gate = self._gates()[best["gate"] - 1]
        was_passing = {r["id"] for r in best_gate.get("passed", [])}
        lost = was_passing - {r["id"] for r in gate.get("passed", [])}  # passed in the best check, not in the attempt
        boot = [f for f in gate["fails"] if f["area"] == "Boot"]
        shown = (boot + [f for f in gate["fails"] if f["id"] in lost and f not in boot])[:SHOWN_REGRESSIONS]
        shown = shown or gate["fails"][:SHOWN_REGRESSIONS]
        changed = store.diff(best["n"], stat=True, to=attempt["n"]).splitlines()[:8]
        _, removed, written = store.restore(best["n"], self.step)
        verify = self._verify_env()
        restarted = bool(verify is not None and self._guard(verify.restart_cluster))
        self.rollbacks += 1
        self.cause_due = CAUSE_REMINDERS if self.has_mem else 0
        self.cause_blocks = CAUSE_BLOCKS if self.has_mem else 0
        record = 'mem note "cause: <one sentence: why the attempt broke those probes>"' if self.has_mem else "state the cause in one sentence in your next THOUGHT"
        lines = [
            f"SUBMIT NOT ACCEPTED, AND YOUR LAST CHANGES WERE ROLLED BACK (harness check {number}).",
            f"Harness check {number} passed {gate['n_pass']} probes; check {best['gate']} passed {best['n_pass']}. The harness put the code of check {best['gate']} "
            f"(checkpoint {best['n']}) back into /app and " + ("restarted /app/start.sh with it." if restarted else "you must restart the cluster to run it.")
            + f" Your attempt is saved as checkpoint {attempt['n']}, so nothing is lost.",
            (f"The cluster did not start with your attempt, so none of the {len(was_passing)} probes that passed in check {best['gate']} could pass:" if boot else
             f"{len(lost)} probes passed in check {best['gate']} and not in your attempt" + (f" ({len(shown)} shown)" if len(lost) > len(shown) else "") + ":"),
            *[f"FAIL {f['id']} [{f['area']}] {f['msg']}"[:300] for f in shown],
            f"What the attempt changed (`ckpt diff {best['n']} {attempt['n']} FILE` shows the lines):",
            *[f"  {line}" for line in changed],
            "Do this now, in this order:",
            f"1. Find the cause. Read the attempt's changes with `ckpt diff {best['n']} {attempt['n']}` and compare them with the failures above.",
            f"2. Record it: {record}",
            "3. Try again in a different way that avoids that cause. Change one thing at a time, restart, and test the probes listed above yourself before you submit.",
            f"If the attempt was nearly right (a typo, a missing import), `ckpt restore {attempt['n']}` brings it back and you can fix it there.",
            f"Check {best['gate']} still had {best_gate['n_fail']} failures to fix; they are listed in that check's message and in the memory block.",
        ]
        out["output"] = "\n".join(lines)
        out.setdefault("extra", {})["harness_event"] = "rolled_back"
        # /app holds the code of the best check again, so that check's result is the true state for the ledger
        if verify is not None and hasattr(verify, "reports"):
            verify.reports.append({"kind": "gate", "label": f"harness check {best['gate']} (its code is back in /app)", "passed": best_gate.get("passed", []),
                                   "fails": best_gate.get("fails", []), "skipped": best_gate.get("skipped", [])})
            if (memory := self._memory_env()) is not None:
                self._guard(lambda: memory.resync(out))
        self._event("rolled_back", gate=number, n_pass=gate["n_pass"], best=best, attempt=attempt["n"], regressed=sorted(lost),
                    removed=removed, written=written, restarted=restarted, rollbacks=self.rollbacks)

    def _on_accept(self) -> None:
        """A submit was accepted. If its harness check passed fewer probes than an earlier one, ship the better code."""
        gates = self._gates()
        if not gates or self.best is None:
            return
        final = gates[-1]
        checked_now = len(gates) > self.seen_gates  # the gate ran on this submit, so on the current code
        if not checked_now:  # accepted without a new check: only trust the last check if the code is unchanged
            marked = [c for c in store.load()["checkpoints"] if c["gate"] == len(gates)]
            if not marked or marked[-1]["fingerprint"] != store.fingerprint():
                self._event("final_unchecked", best=self.best)
                return
        final_spec = (final.get("spec") or {}).get("n_pass", -1)
        fewer_spec_rules = final["n_pass"] == self.best["n_pass"] and 0 <= final_spec < self.best.get("spec_pass", -1)
        if final["n_pass"] >= self.best["n_pass"] and not fewer_spec_rules:
            self._event("final_kept", n_pass=final["n_pass"], best=self.best)
            return
        backup, removed, written = store.restore(self.best["n"], self.step)
        self._event("final_restored", final_pass=final["n_pass"], best=self.best, backup=backup["n"], removed=removed, written=written)
        self._copy_index()

    # ------------------------------------------------------------------ helpers
    def _verify_env(self):
        env = self.inner
        while env is not None:
            if "gates" in vars(env):
                return env
            env = vars(env).get("inner")
        return None

    def _memory_env(self):
        env = self.inner
        while env is not None:
            if hasattr(type(env), "resync"):
                return env
            env = vars(env).get("inner")
        return None

    def _gates(self) -> list[dict]:
        v = self._verify_env()
        return v.gates if v is not None else []

    def _new_gates(self) -> list[dict]:
        gates = self._gates()
        new = gates[self.seen_gates :]
        for gate in new:
            self.seen_gates += 1
            yield gate

    def _out_dir(self) -> Path | None:
        out = getattr(self.agent.config, "output_path", None)
        return Path(out).parent if out else None

    def _copy_index(self) -> None:
        if (d := self._out_dir()) is not None:
            (d / "checkpoint_index.json").write_text(json.dumps(store.load(), indent=1))

    def _event(self, kind: str, **data) -> None:
        if (d := self._out_dir()) is None:
            return
        with (d / "checkpoint_events.jsonl").open("a") as f:
            f.write(json.dumps({"event": kind, "step": self.step, "cost": round(self.agent.cost, 4), **data}) + "\n")

    def _guard(self, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001  fail open: checkpoints must never break a command
            try:
                self._event("error", error=repr(e))
            except Exception:  # noqa: BLE001
                pass
            return None

"""Requirement-ledger memory for mini-swe-agent (milestone 3, improvement 1).

When the agent starts, the harness splits the task's contract (from "## Overview" to the end) into
numbered requirements and keeps them in a ledger file outside /app. The agent reads and updates it
with the `mem` command (see cli.py). After every command the harness appends a short <memory>
block: how many requirements are done, skipped and open, which sections are still open, which open
items name a route that does not appear in /app's code yet, and the agent's last notes. Every
FULL_EVERY commands the block lists every open requirement. The agent never has to scroll back to
the task text to know what is left.

Switched by `agent.enable_memory` in the prompts yaml. Every hook fails open.

With `agent.memory_auto` also on (memory v2), the agent does not have to keep the ledger itself:
after every harness check (the submit gate, and the live checks the harness runs every few minutes when
`check_every_minutes` is set), the sections whose probes all passed count as done and
the ones with a failing probe are open again; the block names the failing sections, and instead of
every open item it lists the next ones to build (failing sections first, then routes not in the
code). That list is shown every FULL_EVERY_AUTO commands and right after a refused submit.
"""

import json
import sys
from pathlib import Path

from minisweagent.memory import ledger

FULL_EVERY = 15
FULL_EVERY_AUTO = 10
FULL_EVERY_COMPACT = 3


def link_on_path(script: Path) -> str | None:
    """Put `script` on PATH by name (/usr/local/bin, else ~/.local/bin). Returns the link made, if any."""
    for d in (Path("/usr/local/bin"), Path.home() / ".local" / "bin"):
        link = d / script.name
        try:
            if link.is_symlink() and link.resolve() == script.resolve():
                return str(link)
            if not link.exists() and d.is_dir():
                link.symlink_to(script)
                return str(link)
        except OSError:
            continue
    return None


def wrap_memory(env, agent, enabled: bool):
    """Wrap `env` with the memory unless it is switched off."""
    return MemoryEnvironment(env, agent) if enabled else env


class MemoryEnvironment:
    def __init__(self, inner, agent):
        self.inner, self.agent = inner, agent
        self.auto = bool(getattr(agent.config, "memory_auto", False))
        self.every = FULL_EVERY_AUTO if self.auto else FULL_EVERY
        if self.auto and getattr(agent.config, "compress_context", False):
            self.every = FULL_EVERY_COMPACT  # only the newest block is sent, so the list costs almost nothing
        self.step = 0
        self.ready = False
        self.last_full = -self.every
        self.synced = 0  # harness checks already applied to the ledger

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        self.step += 1
        if not self.ready:
            self._guard(self._setup)
        out = self.inner.execute(action, cwd, timeout=timeout)
        checked = self.ready and self.auto and bool(self._guard(self._sync))
        if self.ready and (text := self._guard(lambda: self._render(action, checked))):
            out["memory"] = text
        return out

    def _sync(self) -> bool:
        """Apply harness checks of the submit gate that the ledger has not seen yet. True if there were any."""
        reports = getattr(self.inner, "reports", None) or []  # submit gates and the harness's live checks, in order
        if len(reports) <= self.synced:
            return False
        state = ledger.load()
        for report in reports[self.synced :]:
            result = ledger.apply_check(state, report["label"], report.get("passed", []), report["fails"] + report.get("skipped", []), partial=report["kind"] != "gate")
            self._event("check_sync", check=report["label"], source=report["kind"], passed_sections=result["pass"], failed_sections=sorted(result["fail"]),
                        confirmed=sum(v == "pass" for v in state["auto"].values()), reopened=sum(v == "fail" for v in state["auto"].values()))
        self.synced = len(reports)
        ledger.save(state)
        return True

    def _workflow(self, text: str) -> str:
        """Add what the harness itself observed to work (the agent does not have to remember to write it down)."""
        restart = getattr(self.inner, "restart_cmd", None)
        if restart:
            text += f"\nRestart that worked (step {restart['step']}): {' '.join(restart['command'].split())[:300]}"
        return text

    def resync(self, out: dict) -> None:
        """Apply harness reports that arrived after this command's block was written, and write the block again
        (the checkpoints roll the code back after the gate has answered, and then the earlier check is true again)."""
        if self.ready and self.auto and self._guard(self._sync):
            if text := self._guard(lambda: self._workflow(ledger.summary(ledger.load(), ledger.app_source(), True, auto=True))):
                out["memory"] = text

    def serialize(self) -> dict:
        data = self.inner.serialize()
        try:
            state = ledger.load()
            data.setdefault("info", {})["memory"] = {"items": len(state["items"]), "status": state["status"], "notes": state["notes"]}
        except Exception:  # noqa: BLE001
            pass
        return data

    def _setup(self) -> None:
        state = ledger.init(self.agent.extra_template_vars.get("task", ""), auto=self.auto)
        for name in ("ledger.py", "cli.py"):
            (ledger.HOME / name).write_text((Path(__file__).parent / name).read_text())
        script = ledger.HOME / "mem"
        script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{ledger.HOME / "cli.py"}" "$@"\n')
        script.chmod(0o755)
        self.ready = bool(state["items"])
        self._event("setup", items=len(state["items"]), on_path=link_on_path(script), auto=self.auto)

    def _render(self, action: dict, checked: bool = False) -> str:
        state = ledger.load()
        command = action.get("command", "")
        full = (self.step - self.last_full >= self.every and not command.lstrip().startswith("mem show")) or checked
        if full:
            self.last_full = self.step
        text = self._workflow(ledger.summary(state, ledger.app_source(), full, auto=self.auto))
        self._event("render", full=full, mem_command=command.lstrip().startswith("mem"),
                    done=sum(v == "done" for v in state["status"].values()),
                    skipped=sum(v == "skip" for v in state["status"].values()), notes=len(state["notes"]))
        self._copy_state(state)
        return text

    def _out_dir(self) -> Path | None:
        out = getattr(self.agent.config, "output_path", None)
        return Path(out).parent if out else None

    def _copy_state(self, state: dict) -> None:
        if (d := self._out_dir()) is not None:
            (d / "memory_ledger.json").write_text(json.dumps(state, ensure_ascii=False, indent=1))

    def _event(self, kind: str, **data) -> None:
        if (d := self._out_dir()) is None:
            return
        with (d / "memory_events.jsonl").open("a") as f:
            f.write(json.dumps({"event": kind, "step": self.step, "cost": round(self.agent.cost, 4), **data}) + "\n")

    def _guard(self, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001  fail open: memory must never break a command
            try:
                self._event("error", error=repr(e))
            except Exception:  # noqa: BLE001
                pass
            return None

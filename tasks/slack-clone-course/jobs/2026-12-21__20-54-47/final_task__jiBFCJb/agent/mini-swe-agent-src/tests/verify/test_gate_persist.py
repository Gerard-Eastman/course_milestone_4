"""The submit gate's refusal policy: the milestone 3 cap of five, and gate_persist (milestone 4)."""

from types import SimpleNamespace

import pytest

from minisweagent.exceptions import Submitted
from minisweagent.verify import cluster, env


def make(monkeypatch, persist, passes, cost_left=2.0):
    """A gate whose successive checks pass `passes` probes (always with one failure left)."""
    agent = SimpleNamespace(config=SimpleNamespace(cost_limit=3.0, gate_persist=persist, security_checks=False), cost=3.0 - cost_left)
    monkeypatch.setattr(env.VerifyingEnvironment, "_snapshot_base", lambda self: None)
    v = env.VerifyingEnvironment(SimpleNamespace(config=SimpleNamespace(env={})), agent, "enforce")
    seq = iter(passes)
    fps = iter(range(1000))
    monkeypatch.setattr(cluster, "fingerprint", lambda: str(next(fps)))  # /app changes before every submit
    monkeypatch.setattr(v, "_elapsed", lambda: 600.0)
    monkeypatch.setattr(v, "_event", lambda *a, **k: None)

    def gate(fp):
        n = next(seq)
        return {"gate": len(v.gates) + 1, "step": 0, "fingerprint": fp, "seconds": 1, "n_pass": n, "n_fail": 1, "n_skip": 0, "n_error": 0,
                "restarted": True, "pid": 1, "fails": [{"id": "x", "area": "Auth", "msg": "m"}], "passed": [], "skipped": []}

    monkeypatch.setattr(v, "_run_gate", gate)
    return v


def refusals_until_accept(v, limit=40):
    for n in range(limit):
        if v._on_submit(Submitted({"role": "exit"})) is None:
            return n
    pytest.fail("never accepted")


def test_cap_of_five_without_persist(monkeypatch):
    v = make(monkeypatch, False, range(10, 60))  # every check improves
    assert refusals_until_accept(v) == 5


def test_persist_goes_on_while_checks_improve(monkeypatch):
    v = make(monkeypatch, True, range(10, 60))
    assert refusals_until_accept(v) == env.PERSIST_MAX_REFUSALS


def test_persist_stops_after_three_checks_without_a_new_best(monkeypatch):
    v = make(monkeypatch, True, [20, 25, 30, 31, 31, 30, 29, 45])
    # refused at 20, 25, 30, 31 (new bests), at 31 and 30 (first and second check without a new best), accepted at the third
    assert refusals_until_accept(v) == 6
    assert [g["best_before"] for g in v.gates] == [-1, 20, 25, 30, 31, 31, 31]


def test_persist_respects_the_cost_floor(monkeypatch):
    v = make(monkeypatch, True, range(10, 60), cost_left=env.REFUSE_MIN_COST - 0.01)
    assert refusals_until_accept(v) == 0


def test_every_check_is_reported_for_the_ledger(monkeypatch):
    v = make(monkeypatch, True, [20, 25])
    v._on_submit(Submitted({"role": "exit"}))
    assert [(r["kind"], r["label"]) for r in v.reports] == [("gate", "harness check 1")]


def test_resubmitting_code_an_earlier_check_already_refused(monkeypatch):
    """After a rollback /app holds the code of an earlier check again: no new clean replay for the same code."""
    v = make(monkeypatch, True, [30, 10, 99])
    fps = iter(["best", "attempt", "best", "best"])
    monkeypatch.setattr(cluster, "fingerprint", lambda: next(fps))
    assert v._on_submit(Submitted({"role": "exit"})) is not None  # 30: refused
    assert v._on_submit(Submitted({"role": "exit"})) is not None  # 10: refused (a drop; the checkpoints roll it back)
    assert v.refusals == 2 and len(v.gates) == 2
    assert v._on_submit(Submitted({"role": "exit"})) is None  # the code of check 1 again, unchanged: the agent gives up
    assert len(v.gates) == 2


def _live(monkeypatch, v, results):
    monkeypatch.setattr(cluster, "healthy_ports", lambda timeout=1.5: list(cluster.NODE_PORTS))
    monkeypatch.setattr(cluster, "node_pids", lambda: frozenset({1, 2, 3}))
    monkeypatch.setattr(v, "_probes", lambda tier, deadline, only=None: results)
    monkeypatch.setattr(v, "_deps", lambda: [])


def test_the_harness_checks_the_running_cluster_on_its_own_schedule(monkeypatch):
    v = make(monkeypatch, True, [])
    v.check_every, v.last_pids = 360.0, frozenset({1, 2, 3})
    v.last_check_cost = v.agent.cost  # nothing spent since the last check: only the clock counts here
    _live(monkeypatch, v, [{"id": "auth.me", "area": "Auth", "status": "pass", "msg": "", "order": 1},
                           {"id": "acl.files", "area": "Access control", "status": "fail", "msg": "GET /api/files/{id}/download: expected 403, got 200", "order": 2}])
    now = [100.0]
    monkeypatch.setattr(v, "_elapsed", lambda: now[0])
    monkeypatch.setattr(v.inner, "execute", lambda action, cwd="", timeout=None: {"output": "", "returncode": 0}, raising=False)
    out = v.execute({"command": "ls"})
    assert "HARNESS CHECK" not in out["harness"] and v.live_checks == 0  # not due yet
    now[0] = 400.0
    out = v.execute({"command": "ls"})
    assert "HARNESS CHECK" in out["harness"] and "1 passed, 1 failed" in out["harness"] and "FAIL acl.files [Access control]" in out["harness"]
    assert out["extra"]["harness_event"] == "harness_check"  # so the compaction keeps the report
    assert v.reports[-1]["kind"] == "live" and v.reports[-1]["fails"][0]["id"] == "acl.files"
    now[0] = 500.0
    assert "HARNESS CHECK" not in v.execute({"command": "ls"})["harness"]  # next one is due at 760 s
    now[0] = 2700.0  # too close to the end for a live check (and the time guard would act first in a real run)
    v.finishing = True
    assert "HARNESS CHECK" not in v.execute({"command": "ls"})["harness"]


def test_no_live_checks_without_the_setting(monkeypatch):
    v = make(monkeypatch, False, [])
    _live(monkeypatch, v, [])
    v.last_pids = frozenset({1, 2, 3})
    monkeypatch.setattr(v, "_elapsed", lambda: 900.0)
    monkeypatch.setattr(v.inner, "execute", lambda action, cwd="", timeout=None: {"output": "", "returncode": 0}, raising=False)
    out = v.execute({"command": "ls"})
    assert "HARNESS CHECK" not in out["harness"] and v.reports == []


def test_cost_limit_exit_gets_a_last_check(monkeypatch):
    v = make(monkeypatch, True, [30, 22])
    assert v._on_submit(Submitted({"role": "exit"})) is not None
    v.finish("LimitsExceeded")
    assert len(v.gates) == 2 and v.gates[-1]["final"] and v.gates[-1]["refused"] is False and v.gates[-1]["best_before"] == 30
    v.finish("LimitsExceeded")  # only once
    assert len(v.gates) == 2


def test_no_last_check_without_persist_or_for_checked_code(monkeypatch):
    v = make(monkeypatch, False, [30])
    v.finish("LimitsExceeded")
    assert v.gates == []
    w = make(monkeypatch, True, [30])
    monkeypatch.setattr(cluster, "fingerprint", lambda: "same")
    assert w._on_submit(Submitted({"role": "exit"})) is not None
    w.finish("LimitsExceeded")
    assert len(w.gates) == 1


def test_time_guard_ends_the_run_with_a_last_check(monkeypatch):
    v = make(monkeypatch, True, [33])
    monkeypatch.setattr(v, "_elapsed", lambda: env.TIME_LIMIT - env.FORCE_FINISH_SECONDS + 10)
    ran = []
    monkeypatch.setattr(v.inner, "execute", lambda *a, **k: ran.append(1), raising=False)
    with pytest.raises(Submitted) as stop:
        v.execute({"command": "sed -i s/a/b/ server.py"})
    assert not ran  # the agent's command is not run any more
    assert stop.value.messages[0]["extra"]["ended_by"] == "harness_time_guard" and stop.value.messages[0]["extra"]["exit_status"] == "Submitted"
    assert len(v.gates) == 1 and v.gates[0]["refused"] is False


def test_no_time_guard_without_persist(monkeypatch):
    v = make(monkeypatch, False, [])
    monkeypatch.setattr(v, "_elapsed", lambda: env.TIME_LIMIT - 20)
    monkeypatch.setattr(cluster, "node_pids", lambda: frozenset())
    monkeypatch.setattr(v.inner, "execute", lambda *a, **k: {"output": "", "returncode": 0}, raising=False)
    assert v.execute({"command": "ls"})["returncode"] == 0


def test_the_harness_remembers_the_command_that_restarted_the_cluster(monkeypatch):
    v = make(monkeypatch, True, [])
    pids = [frozenset()]
    monkeypatch.setattr(cluster, "node_pids", lambda: pids[0])
    monkeypatch.setattr(cluster, "healthy_ports", lambda timeout=1.5: list(cluster.NODE_PORTS))
    monkeypatch.setattr(v, "_alarm", lambda: [])
    monkeypatch.setattr(v.inner, "execute", lambda action, cwd="", timeout=None: {"output": "", "returncode": 0}, raising=False)
    v.execute({"command": "ls"})
    assert v.restart_cmd is None
    pids[0] = frozenset({11, 12, 13})
    v.execute({"command": "cd /app && ./start.sh > /tmp/s.log 2>&1 &"})
    assert v.restart_cmd == {"step": 2, "command": "cd /app && ./start.sh > /tmp/s.log 2>&1 &"}
    v.execute({"command": "curl -s localhost:8000/api/health"})  # same processes: not a restart
    assert v.restart_cmd["step"] == 2
    pids[0] = frozenset({21, 22, 23})
    v.execute({"command": "x" * 500})  # a restart inside a long file-writing command is not a reusable command
    assert v.restart_cmd["step"] == 2


def test_a_live_check_is_also_due_after_a_tenth_of_the_budget(monkeypatch):
    """On a fast platform the budget ends the run long before the clock: checks must follow the spending too."""
    v = make(monkeypatch, True, [])
    v.check_every, v.last_pids = 360.0, frozenset({1, 2, 3})
    _live(monkeypatch, v, [{"id": "auth.me", "area": "Auth", "status": "pass", "msg": "", "order": 1}])
    monkeypatch.setattr(v, "_elapsed", lambda: 100.0)  # the clock alone would wait until 360 s
    monkeypatch.setattr(v.inner, "execute", lambda action, cwd="", timeout=None: {"output": "", "returncode": 0}, raising=False)
    v.agent.cost = 0.20
    assert "HARNESS CHECK" not in v.execute({"command": "ls"})["harness"]
    v.agent.cost = 0.31
    assert "HARNESS CHECK" in v.execute({"command": "ls"})["harness"] and v.last_check_cost == 0.31
    v.agent.cost = 0.50
    assert "HARNESS CHECK" not in v.execute({"command": "ls"})["harness"]
    v.agent.cost = 0.62
    assert "HARNESS CHECK" in v.execute({"command": "ls"})["harness"]
    v.agent.cost = 2.80  # too little budget left for the agent to act on a report
    assert "HARNESS CHECK" not in v.execute({"command": "ls"})["harness"]

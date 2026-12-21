"""Milestone 4: with every probe passing, the gate runs the spec's own final checks and refuses while they fail."""

from pathlib import Path
from types import SimpleNamespace

from minisweagent.exceptions import Submitted
from minisweagent.verify import cluster, env, speccheck


def write_check(spec: Path, component: str, number: int, selection: str, body: str = "echo 'RESULT: 1 passed, 0 failed, 0 skipped in 0.1s'"):
    d = spec / component / "checks"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"check_{component}_{number}.sh"
    f.write_text(f'#!/bin/bash\n# exec "$PY" run_checks.py --part "$D/check.py" "{selection}" 1\n{body}\n')
    return f


def test_rule_ids_expand_ranges(tmp_path):
    f = write_check(tmp_path, "clients", 8, "M0-1-M0-3,R7,E40-E42")
    assert speccheck.rule_ids(f) == {"M0-1", "M0-2", "M0-3", "R7", "E40", "E41", "E42"}


def test_select_takes_the_last_check_and_earlier_ones_with_other_rules(tmp_path):
    write_check(tmp_path, "roles", 1, "A1-A5")
    write_check(tmp_path, "roles", 2, "A1-A9")  # cumulative: only the last one runs
    write_check(tmp_path, "clients", 3, "E1-E39")
    write_check(tmp_path, "clients", 7, "E40-E60")  # covered by 8
    write_check(tmp_path, "clients", 8, "E40-E73")  # not cumulative: 3 runs too
    write_check(tmp_path, "cluster", 2, "D1-D9")
    (tmp_path / "roles" / "checks" / "lib.sh").write_text("")
    names = ["/".join(p.parts[-3:]) for p in speccheck.select(tmp_path)]
    assert names == ["clients/checks/check_clients_3.sh", "clients/checks/check_clients_8.sh", "roles/checks/check_roles_2.sh", "cluster/checks/check_cluster_2.sh"]
    assert speccheck.select(tmp_path / "empty") == []


def test_run_counts_rules_from_the_result_line_and_keeps_fail_lines(tmp_path):
    f = write_check(tmp_path, "x", 1, "X1-X5", "echo 'FAIL X2 something: expected 403, got 200'\necho 'RESULT: 3 passed, 1 failed, 1 skipped in 0.2s'\nexit 1")
    r = speccheck.run(f, {"PATH": "/usr/bin:/bin"})
    assert (r["n_pass"], r["n_fail"], r["n_skip"], r["code"]) == (3, 1, 1, 1)
    assert r["lines"] == ["FAIL X2 something: expected 403, got 200"] and r["name"] == "x/checks/check_x_1.sh"


def test_run_prefers_the_per_rule_result_file_and_never_restarts(tmp_path):
    body = 'echo "{\\"status\\": {\\"X1\\": \\"pass\\", \\"X2\\": \\"fail\\"}}" > "$CHECK_RESULT_FILE"\necho "restart allowed: ${CHECK_NO_RESTART:-yes}"\necho "RESULT: 9 passed, 9 failed, 0 skipped"'
    r = speccheck.run(write_check(tmp_path, "x", 1, "X1-X2", body), {"PATH": "/usr/bin:/bin"})
    assert r["status"] == {"X1": "pass", "X2": "fail"} and (r["n_pass"], r["n_fail"]) == (1, 1)


def test_run_kills_a_check_that_hangs(tmp_path):
    r = speccheck.run(write_check(tmp_path, "x", 1, "X1", "sleep 30"), {"PATH": "/usr/bin:/bin"}, timeout=1)
    assert r["code"] == 124 and r["n_fail"] == 1 and "did not finish" in r["lines"][0] and r["seconds"] < 10


def test_merge_counts_a_rule_once_and_a_failure_wins():
    a = {"name": "a", "n_pass": 2, "n_fail": 0, "n_skip": 0, "status": {"R1": "pass", "R2": "pass"}, "lines": [], "code": 0, "seconds": 1}
    b = {"name": "b", "n_pass": 1, "n_fail": 1, "n_skip": 0, "status": {"R2": "fail", "E1": "pass"}, "lines": ["FAIL R2 x"], "code": 1, "seconds": 1}
    m = speccheck.merge([a, b])
    assert (m["n_pass"], m["n_fail"], m["n_skip"]) == (2, 1, 0) and m["lines"] == {"b": ["FAIL R2 x"]}


def test_shown_lines_take_turns_and_put_causes_first():
    spec = {"lines": {"a": ["FAIL A2 x: same failure as A1", "FAIL A1 cause"], "b": ["FAIL B1 cause", "FAIL B2 other"]}}
    assert speccheck.shown_lines(spec, 3) == ["FAIL A1 cause", "FAIL B1 cause", "FAIL A2 x: same failure as A1"]


def make(monkeypatch, spec_passes, probe_fails=0, cost_left=2.0, elapsed=600.0, persist=True):
    """A gate whose probes pass (59) and whose spec checks pass `spec_passes` rules of 20 in turn (None: no /spec checks)."""
    agent = SimpleNamespace(config=SimpleNamespace(cost_limit=3.0, gate_persist=persist, security_checks=False), cost=3.0 - cost_left)
    monkeypatch.setattr(env.VerifyingEnvironment, "_snapshot_base", lambda self: None)
    v = env.VerifyingEnvironment(SimpleNamespace(config=SimpleNamespace(env={})), agent, "enforce")
    seq, fps = iter(spec_passes), iter(range(1000))
    monkeypatch.setattr(cluster, "fingerprint", lambda: str(next(fps)))
    monkeypatch.setattr(v, "_elapsed", lambda: elapsed)
    monkeypatch.setattr(v, "_event", lambda *a, **k: None)
    v.spec_scripts = [Path("/spec/clients/checks/check_clients_8.sh")]
    ran = []

    def gate(fp):
        spec = None
        if not probe_fails and v._spec_due():  # as _run_gate does
            n = next(seq)
            ran.append(n)
            spec = None if n is None else {"n_pass": n, "n_fail": 20 - n, "n_skip": 0, "lines": {"clients/checks/check_clients_8.sh": ["FAIL E47 the cause"] if n < 20 else []},
                                           "checks": [{"name": "clients/checks/check_clients_8.sh", "n_pass": n, "n_fail": 20 - n, "n_skip": 0, "code": 1, "seconds": 1}]}
        fails = [{"id": "x", "area": "Auth", "msg": "m"}] * probe_fails
        return {"gate": len(v.gates) + 1, "spec": spec, "step": 0, "fingerprint": fp, "seconds": 1, "n_pass": 59 - probe_fails, "n_fail": probe_fails, "n_skip": 0, "n_error": 0,
                "restarted": True, "pid": 1, "fails": fails, "passed": [], "skipped": []}

    monkeypatch.setattr(v, "_run_gate", gate)
    return v, ran


def submit(v):
    return v._on_submit(Submitted({"role": "exit"}))


def test_refused_while_spec_rules_fail_and_accepted_when_all_pass(monkeypatch):
    v, _ = make(monkeypatch, [10, 15, 20])
    first = submit(v)
    assert first["extra"] == {"harness_event": "submit_refused", "gate": 1, "spec": True}
    assert "All 59 contract probes pass" in first["output"] and "10 rules passed, 10 failed" in first["output"]
    assert "bash /spec/clients/checks/check_clients_8.sh: 10 passed, 10 failed" in first["output"] and "FAIL E47 the cause" in first["output"]
    assert submit(v) is not None and submit(v) is None
    assert v.spec_refusals == 2 and v.refusals == 0 and [g["refused"] for g in v.gates] == [True, True, False]


def test_gives_way_after_two_submits_without_more_passing_rules(monkeypatch):
    v, ran = make(monkeypatch, [10, 10, 9, 20])
    assert submit(v) is not None  # 10: a first result
    assert submit(v) is not None  # 10 again: one submit without progress is still refused
    assert submit(v) is None  # 9: the second one is accepted
    assert ran == [10, 10, 9] and v.spec_refusals == 2


def test_at_most_six_spec_refusals(monkeypatch):
    v, _ = make(monkeypatch, range(1, 20))
    n = 0
    while submit(v) is not None:
        n += 1
    assert n == env.SPEC_MAX_REFUSALS


def test_spec_checks_are_not_run_without_time_or_budget_or_with_the_switch_off(monkeypatch):
    for kwargs in ({"elapsed": env.TIME_LIMIT - env.SPEC_MIN_SECONDS + 1}, {"cost_left": env.SPEC_MIN_COST - 0.01}, {"persist": False}):
        v, ran = make(monkeypatch, [10], **kwargs)
        assert submit(v) is None and ran == []


def test_an_empty_spec_changes_nothing(monkeypatch, tmp_path):
    v, ran = make(monkeypatch, [10])
    v.spec_scripts = None
    monkeypatch.setattr(env, "SPEC_DIR", tmp_path)
    assert submit(v) is None and ran == [] and v.spec_scripts == []


def test_failing_probes_come_first(monkeypatch):
    v, ran = make(monkeypatch, [10], probe_fails=2)
    out = submit(v)
    assert out is not None and "spec" not in out["extra"] and ran == [] and v.refusals == 1 and v.spec_refusals == 0


def test_resubmitting_unchanged_code_after_a_spec_refusal(monkeypatch):
    v, _ = make(monkeypatch, [10, 20])
    fps = iter(["a", "a", "b"])
    monkeypatch.setattr(cluster, "fingerprint", lambda: next(fps))
    assert submit(v)["extra"].get("spec") is True
    again = submit(v)
    assert "has not changed" in again["output"] and "the same 10 failures remain" in again["output"] and len(v.gates) == 1
    assert submit(v) is None  # changed code, all 20 pass

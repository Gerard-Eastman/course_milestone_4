import types

import pytest

from minisweagent import checkpoint
from minisweagent.checkpoint import cli, store
from minisweagent.exceptions import Submitted
from minisweagent.verify import cluster


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "app"
    (root / "data").mkdir(parents=True)
    monkeypatch.setattr(cluster, "APP", root)
    monkeypatch.setattr(store, "APP", root)
    monkeypatch.setattr(store, "HOME", tmp_path / "ckpt")
    monkeypatch.setattr(store, "INDEX", tmp_path / "ckpt" / "index.json")
    monkeypatch.setattr(checkpoint, "link_on_path", lambda script: None)
    return root


def write(root, files):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def test_snapshot_restore_diff_keep_data(app):
    write(app, {"server.py": "v1", "static/app.js": "a", "data/db.json": "rows", "state.json": "{}", "requirements.txt": "aiohttp", "notes.txt": "n"})
    first = store.snapshot(1, "auto")
    assert first["files"] == ["requirements.txt", "server.py", "static/app.js"]
    write(app, {"server.py": "v2", "extra.py": "new", "data/db.json": "more rows", "state.json": "{\"users\": 1}"})
    assert "server.py: edited, +1 -1" in store.diff(first["n"], stat=True)
    assert "extra.py: added" in store.diff(first["n"], stat=True)
    backup, removed, written = store.restore(first["n"], 5)
    assert (removed, written) == (["extra.py"], ["server.py"])
    assert (app / "server.py").read_text() == "v1"
    assert (app / "data/db.json").read_text() == "more rows"
    assert (app / "state.json").read_text() == '{"users": 1}'
    assert store.find(store.load(), backup["n"])["kind"] == "backup"
    assert store.diff(first["n"]) == f"/app's source files are the same as checkpoint {first['n']}."


def test_auto_checkpoints_are_pruned_but_others_kept(app, monkeypatch):
    monkeypatch.setattr(store, "MAX_AUTO", 2)
    write(app, {"a.py": "0"})
    store.snapshot(0, "manual", "keep me")
    for i in range(1, 5):
        write(app, {"a.py": str(i)})
        store.snapshot(i, "auto")
    kinds = [(c["n"], c["kind"]) for c in store.load()["checkpoints"]]
    assert kinds == [(1, "manual"), (4, "auto"), (5, "auto")]
    assert not (store.HOME / "2").exists()


def test_cli(app, capsys):
    write(app, {"server.py": "v1"})
    assert cli.main(["save", "before", "refactor"]) == 0
    write(app, {"server.py": "v2"})
    assert cli.main(["list"]) == 0
    assert "saved by you, before refactor" in capsys.readouterr().out
    assert cli.main(["restore", "9"]) == 1
    assert cli.main(["restore", "1"]) == 0
    assert (app / "server.py").read_text() == "v1"


class FakeGate:
    """Stands in for the verify harness: records a check with a probe count on every submit.
    A score of None accepts the submit without a check (as the harness does when time is short)."""

    def __init__(self, scores):
        self.gates, self.scores = [], list(scores)

    def execute(self, action, cwd="", *, timeout=None):
        if action["command"] != "submit":
            return {"output": "", "returncode": 0}
        score = self.scores.pop(0)
        if score is None:
            raise Submitted({"role": "exit", "content": "", "extra": {}})
        n_pass, refused = score
        self.gates.append({"fingerprint": cluster.fingerprint(), "n_pass": n_pass, "refused": refused})
        if refused:
            return {"output": "SUBMIT NOT ACCEPTED", "returncode": 1}
        raise Submitted({"role": "exit", "content": "", "extra": {}})


def test_worse_final_check_ships_best_checked_code(app):
    agent = types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)
    env = checkpoint.CheckpointEnvironment(FakeGate([(44, True), (33, True), (33, False)]), agent)
    write(app, {"server.py": "good"})
    assert "Checkpoint 1 saved (server.py)" in env.execute({"command": "edit"})["checkpoint"]
    env.execute({"command": "submit"})
    write(app, {"server.py": "slow fix", "cache.py": "x"})
    env.execute({"command": "edit"})
    hint = env.execute({"command": "submit"})["checkpoint"]
    assert "fewer than check 1 (44, checkpoint 1)" in hint
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "good"
    assert not (app / "cache.py").exists()


def test_better_final_check_is_kept(app):
    agent = types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)
    env = checkpoint.CheckpointEnvironment(FakeGate([(30, True), (40, False)]), agent)
    write(app, {"server.py": "v1"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "v2"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "v2"


def agent():
    return types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)


def test_data_writes_make_no_checkpoint(app):
    env = checkpoint.CheckpointEnvironment(FakeGate([]), agent())
    write(app, {"server.py": "v1"})
    assert "Checkpoint 1 saved" in env.execute({"command": "edit"})["checkpoint"]
    write(app, {"state.json": "{1}", "server.log": "x", "data/x.db": "y"})
    assert "checkpoint" not in env.execute({"command": "run"})
    assert len(store.load()["checkpoints"]) == 1


def test_unchecked_final_code_is_kept(app):
    env = checkpoint.CheckpointEnvironment(FakeGate([(44, True), (20, True), None]), agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "worse"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "new, never checked"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "new, never checked"


def test_accepted_unchanged_after_worse_check_ships_best(app):
    env = checkpoint.CheckpointEnvironment(FakeGate([(44, True), (20, True), None]), agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "worse"})
    env.execute({"command": "submit"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "good"


# ---------------------------------------------------------------- milestone 4: roll back, explain, retry
class Gate4(FakeGate):
    """A gate that reports which probes passed and failed, can restart the cluster, and has a last check."""

    def __init__(self, scores, final=None):
        super().__init__(scores)
        self.restarts, self.final = 0, final

    def execute(self, action, cwd="", *, timeout=None):
        if action["command"] != "submit":
            return {"output": "", "returncode": 0}
        passed, refused = self.scores.pop(0)
        ids = [f"p{i}" for i in range(50)]
        self.gates.append({"fingerprint": cluster.fingerprint(), "n_pass": passed, "refused": refused, "n_fail": 50 - passed,
                           "passed": [{"id": i, "area": "Messages"} for i in ids[:passed]],
                           "fails": [{"id": i, "area": "Messages", "msg": f"{i} expected 200, got 500"} for i in ids[passed:]]})
        if refused:
            return {"output": "SUBMIT NOT ACCEPTED (the usual list of failures)", "returncode": 1, "extra": {"harness_event": "submit_refused"}}
        raise Submitted({"role": "exit", "content": "", "extra": {}})

    def restart_cluster(self):
        self.restarts += 1
        return True

    def finish(self, status):
        if self.final is not None:
            self.gates.append({"fingerprint": cluster.fingerprint(), "n_pass": self.final, "refused": False, "final": True, "n_fail": 50 - self.final, "passed": [], "fails": []})


def retry_agent(**config):
    return types.SimpleNamespace(config=types.SimpleNamespace(output_path=None, rollback_retry=True, enable_memory=True, gate_persist=True, **config), cost=0.0)


def test_a_drop_is_rolled_back_with_a_post_mortem(app):
    gate = Gate4([(36, True), (6, True)])
    env = checkpoint.CheckpointEnvironment(gate, retry_agent())
    write(app, {"server.py": "good\n", "static/app.js": "a"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "good\nrewrite that breaks the boot\n", "cache.py": "x"})
    out = env.execute({"command": "submit"})
    # the best checked code is back, the cluster runs it, and the attempt is still there
    assert (app / "server.py").read_text() == "good\n" and not (app / "cache.py").exists() and gate.restarts == 1
    text = out["output"]
    assert text.startswith("SUBMIT NOT ACCEPTED, AND YOUR LAST CHANGES WERE ROLLED BACK (harness check 2).")
    assert "check 2 passed 6 probes; check 1 passed 36" in text and "the usual list of failures" not in text
    assert "FAIL p6 [Messages] p6 expected 200, got 500" in text and "30 probes passed in check 1 and not in your attempt (6 shown):" in text
    assert "FAIL p40" not in text  # failed in both: not the attempt's fault
    assert "server.py: edited, +1 -0" in text and "cache.py: added" in text
    assert 'mem note "cause:' in text and "ckpt diff 1 2" in text and "`ckpt restore 2` brings it back" in text
    assert out["extra"]["harness_event"] == "rolled_back"
    assert cli.main(["restore", "2"]) == 0 and "rewrite" in (app / "server.py").read_text()  # nothing is lost


def test_the_cause_note_is_enforced_after_a_rollback(app):
    env = checkpoint.CheckpointEnvironment(Gate4([(36, True), (6, True)]), retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "bad"})
    env.execute({"command": "submit"})
    # reading is allowed (with a reminder); changing files is held until the cause is written down
    assert "Reminder" in env.execute({"command": "ckpt diff 1 2"})["checkpoint"]
    held = env.execute({"command": "sed -i s/a/b/ /app/server.py"})
    assert held["output"].startswith("NOT RUN.") and held["returncode"] == 1 and held["extra"]["harness_event"] == "blocked"
    assert 'mem note "cause:' in held["output"] and "1 more time)" in held["output"]
    assert "checkpoint" not in env.execute({"command": 'mem note "cause: I replaced the store with a blocking client"'})
    assert "NOT RUN" not in env.execute({"command": "sed -i s/a/b/ /app/server.py"})["output"]


def test_the_hold_gives_way_after_two_blocks(app):
    env = checkpoint.CheckpointEnvironment(Gate4([(36, True), (6, True)]), retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "bad"})
    env.execute({"command": "submit"})
    edit = {"command": "cat > /app/server.py <<'EOF'\nnew\nEOF"}
    assert env.execute(edit)["output"].startswith("NOT RUN.")
    assert "the next one will run" in env.execute(edit)["output"]
    assert "NOT RUN" not in env.execute(edit)["output"]  # the agent is never stuck


def test_what_counts_as_a_command_that_changes_files():
    writes = ["cat > a.py <<'EOF'\nx\nEOF", "echo x >> /app/a.py", "sed -i 's/a/b/' f.py", "python3 - <<'PY'\nopen('f','w')\nPY", "rm -rf data",
              "ckpt restore 3", "git checkout .", "printf x | tee f.py", "cp a b", "python3 -c \"open('f','w')\""]
    reads = ["ckpt diff 1 2", "cat /app/server.py | head -50", "grep -n route server.py 2>/dev/null", "ls -la /app > /dev/null", "curl -s localhost:8000/api/health 2>&1",
             "sed -n '1,40p' server.py", "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", "mem show Auth", "ckpt list"]
    assert all(checkpoint.WRITES.search(c) for c in writes), [c for c in writes if not checkpoint.WRITES.search(c)]
    assert not any(checkpoint.WRITES.search(c) for c in reads), [c for c in reads if checkpoint.WRITES.search(c)]


def test_small_drops_and_runs_without_the_switch_keep_the_milestone_3_behaviour(app):
    env = checkpoint.CheckpointEnvironment(Gate4([(36, True), (35, True)]), retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "one probe worse"})
    out = env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "one probe worse" and "fewer than check 1" in out["checkpoint"] and "ROLLED BACK" not in out["output"]
    off = checkpoint.CheckpointEnvironment(Gate4([(36, True), (6, True)]), agent())
    write(app, {"server.py": "good 2"})
    off.execute({"command": "submit"})
    write(app, {"server.py": "bad 2"})
    out = off.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "bad 2" and "ROLLED BACK" not in out["output"]


def test_at_most_three_rollbacks(app):
    gate = Gate4([(36, True), (6, True), (7, True), (8, True), (9, True)])
    env = checkpoint.CheckpointEnvironment(gate, retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    for k in range(4):
        write(app, {"server.py": f"bad {k}"})
        out = env.execute({"command": "submit"})
    assert gate.restarts == checkpoint.MAX_ROLLBACKS == 3 and "ROLLED BACK" not in out["output"] and (app / "server.py").read_text() == "bad 3"


def test_retry_that_beats_the_best_becomes_the_new_best(app):
    env = checkpoint.CheckpointEnvironment(Gate4([(36, True), (6, True), (41, False)]), retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "bad"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "second approach"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "second approach"


def test_run_that_ends_without_a_submit_ships_the_better_of_final_and_best(app):
    # the cost limit ends the run; the gate's last check says the final code is worse than the best one
    env = checkpoint.CheckpointEnvironment(Gate4([(36, True)], final=20), retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "half-finished edit"})
    env.execute({"command": "edit"})
    env.finish("LimitsExceeded")
    assert (app / "server.py").read_text() == "good"
    # ... and a final code that is better is kept
    env = checkpoint.CheckpointEnvironment(Gate4([(36, True)], final=40), retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "finished edit"})
    env.execute({"command": "edit"})
    env.finish("LimitsExceeded")
    assert (app / "server.py").read_text() == "finished edit"


def test_diff_between_two_checkpoints(app, capsys):
    write(app, {"server.py": "a\nb\n"})
    one = store.snapshot(1, "auto")
    write(app, {"server.py": "a\nB\nc\n"})
    two = store.snapshot(2, "auto")
    write(app, {"server.py": "something else entirely"})
    assert store.diff(one["n"], stat=True, to=two["n"]) == "server.py: edited, +2 -1"
    assert cli.main(["diff", "1", "2"]) == 0
    shown = capsys.readouterr().out
    assert "+++ checkpoint-2/server.py" in shown and "+B" in shown and "something else" not in shown


def test_rollback_with_a_cluster_that_did_not_start_and_the_ledger_follows(app):
    class BootGate(Gate4):
        reports: list = []

        def execute(self, action, cwd="", *, timeout=None):
            out = super().execute(action, cwd, timeout=timeout)
            if len(self.gates) == 2 and action["command"] == "submit":
                self.gates[-1].update(passed=[], fails=[{"id": "boot.health", "area": "Boot", "msg": "GET /api/health did not return 200"}], n_pass=0)
            return out

    gate = BootGate([(36, True), (0, True)])
    env = checkpoint.CheckpointEnvironment(gate, retry_agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "import nothing_there"})
    text = env.execute({"command": "submit"})["output"]
    assert "The cluster did not start with your attempt, so none of the 36 probes that passed in check 1 could pass:" in text
    assert "FAIL boot.health [Boot]" in text
    # the best check's result is handed to the ledger again, because its code is what /app holds now
    assert gate.reports[-1]["label"] == "harness check 1 (its code is back in /app)" and len(gate.reports[-1]["passed"]) == 36


def test_finish_does_nothing_in_the_milestone_3_setting(app):
    env = checkpoint.CheckpointEnvironment(Gate4([(36, True)], final=20), agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "half-finished edit"})
    env.finish("LimitsExceeded")
    assert (app / "server.py").read_text() == "half-finished edit"


class SpecGate(FakeGate):
    """Every probe passes (59); the score is the number of rules the spec's own checks passed (None: not run)."""

    def execute(self, action, cwd="", *, timeout=None):
        if action["command"] != "submit":
            return {"output": "", "returncode": 0}
        spec_pass, refused = self.scores.pop(0)
        self.gates.append({"fingerprint": cluster.fingerprint(), "n_pass": 59, "refused": refused, "spec": None if spec_pass is None else {"n_pass": spec_pass}})
        if refused:
            return {"output": "SUBMIT NOT ACCEPTED", "returncode": 1, "extra": {"harness_event": "submit_refused", "spec": True}}
        raise Submitted({"role": "exit", "content": "", "extra": {}})


def test_with_equal_probes_the_code_that_passed_more_spec_rules_is_the_best(app):
    agent = types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)
    env = checkpoint.CheckpointEnvironment(SpecGate([(149, True), (170, True), (160, False)]), agent)
    for code in ("first", "more rules", "broke some"):
        write(app, {"server.py": code})
        env.execute({"command": "edit"})
        if code == "broke some":
            with pytest.raises(Submitted):
                env.execute({"command": "submit"})
        else:
            assert "checkpoint" not in env.execute({"command": "submit"}) or "fewer than" not in env.execute({"command": "noop"}).get("checkpoint", "")
    assert env.best["spec_pass"] == 170 and (app / "server.py").read_text() == "more rules"


def test_a_final_check_without_spec_results_keeps_the_final_code(app):
    agent = types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)
    env = checkpoint.CheckpointEnvironment(SpecGate([(149, True), (None, False)]), agent)
    write(app, {"server.py": "first"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "final"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "final"


class LiveGate(FakeGate):
    """A run that never submits: the harness checks the running cluster ("live"), and at the cost limit the final
    code from a clean start (finish). _run_gate re-tests whatever is in /app then."""

    def __init__(self, final, retest):
        super().__init__([])
        self.reports, self.final, self.retest = [], final, retest

    def execute(self, action, cwd="", *, timeout=None):
        if action["command"].startswith("live"):
            n = int(action["command"].split()[1])
            self.reports.append({"kind": "live", "passed": [{"id": str(i)} for i in range(n)], "fails": []})
            return {"output": "", "returncode": 0, "extra": {"harness_event": "harness_check"}}
        return {"output": "", "returncode": 0}

    def finish(self, status):
        self.gates.append({"gate": 1, "fingerprint": cluster.fingerprint(), "n_pass": self.final, "refused": False, "final": True, "passed": [], "fails": []})

    def _run_gate(self, fp):
        return {"gate": len(self.gates) + 1, "fingerprint": fp, "n_pass": self.retest, "passed": [], "fails": [], "skipped": []}

    def _record_gate(self, gate):
        self.gates.append(gate)


def ended_mid_edit(app, final, retest, live=57):
    env = checkpoint.CheckpointEnvironment(LiveGate(final, retest), retry_agent())
    write(app, {"server.py": "works"})
    env.execute({"command": f"live {live}"})
    write(app, {"server.py": "half an edit"})
    env.execute({"command": "edit"})
    env.finish("LimitsExceeded")
    return env


def test_a_run_that_ends_mid_edit_without_a_submit_gets_the_last_working_code_back(app):
    env = ended_mid_edit(app, final=0, retest=58)
    assert (app / "server.py").read_text() == "works"
    assert env.inner.gates[-1]["rescue"] is True and env.live_best["n_pass"] == 57


def test_the_rescue_is_dropped_when_the_old_code_is_no_better_from_a_clean_start(app):
    env = ended_mid_edit(app, final=40, retest=12)
    assert (app / "server.py").read_text() == "half an edit"


def test_no_rescue_when_the_final_code_is_about_as_good(app):
    env = ended_mid_edit(app, final=56, retest=58)
    assert (app / "server.py").read_text() == "half an edit" and len(env.inner.gates) == 1

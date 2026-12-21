"""Memory v2 (memory_auto): the ledger follows the submit gate's harness checks."""

from pathlib import Path
from types import SimpleNamespace

from minisweagent.memory import MemoryEnvironment, cli, ledger

TASK = """## Overview

Build it at `/app`.

## API contract
### Auth
- `POST /api/auth/register` — body `{username}`.
- `GET /api/auth/me` — returns `200 {user}`.
### Channels
- `POST /api/workspaces/{id}/channels` — create.
- `POST /api/channels/{id}/join` — join.
### User groups, invitations, roles
- `PATCH /api/workspaces/{id}/members/{user_id}` — change a role.
### Prohibited approaches
- no SQLite shared by the nodes
"""

REAL = Path(__file__).parents[3] / "tasks/slack-clone-course/course-staff-files/final_task/instruction.md"


def _home(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "HOME", tmp_path)
    monkeypatch.setattr(ledger, "STATE", tmp_path / "ledger.json")


def test_check_marks_sections_and_overrules_the_agent(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    state = ledger.init(TASK, auto=True)
    assert state["mode"] == "auto"
    state["status"] = {"4": "done", "7": "skip"}  # the agent marked a channel item done and skipped the last one
    passed = [{"id": "auth.register", "area": "Auth"}, {"id": "auth.me", "area": "Auth"}, {"id": "roles.patch", "area": "Roles"}]
    failed = [{"id": "ch.join", "area": "Channels"}, {"id": "boot.health", "area": "Boot"}]
    result = ledger.apply_check(state, 2, passed, failed)
    assert result == {"number": 2, "label": "harness check 2", "pass": ["Auth", "User groups, invitations, roles"], "fail": {"Channels": ["ch.join"]}, "items": {}}
    marks = {i["n"]: ledger.effective(state, i) for i in state["items"]}
    # Overview untested -> open; Auth and roles passed -> done; Channels failed -> open although marked done; skip stays
    assert marks == {1: "open", 2: "done", 3: "done", 4: "open", 5: "open", 6: "done", 7: "skip"}
    nxt = ledger.next_items(state, source="", k=3)
    assert [(i["n"], why) for i, why in nxt] == [(4, "failing: ch.join"), (5, "failing: ch.join"), (1, "")]
    text = ledger.summary(state, source="", full=True, auto=True)
    assert "3/7 requirements done (3 confirmed by harness check 2), 1 skipped, 3 open" in text
    assert "Harness check 2 failed in: Channels (ch.join)" in text
    assert "Build next" in text and "[failing: ch.join]" in text


def test_a_later_passing_check_closes_the_section(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    state = ledger.init(TASK, auto=True)
    ledger.apply_check(state, 1, [], [{"id": "ch.join", "area": "Channels"}])
    ledger.apply_check(state, 2, [{"id": "ch.join", "area": "Channels"}, {"id": "ch.create", "area": "Channels"}], [])
    assert all(ledger.effective(state, i) == "done" for i in state["items"] if i["section"] == "Channels")
    assert state["check"]["fail"] == {}


def test_mem_show_is_capped_only_in_auto_mode(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch)
    big = "## Overview\n\n" + "".join(f"- item {n} " + "x" * 600 + "\n" for n in range(60))
    ledger.init(big, auto=True)
    assert cli.main(["show"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == cli.SHOW_MAX + 1 and "35 more open items" in out and len(out) < 12_000
    (tmp_path / "ledger.json").unlink()
    ledger.init(big)  # memory v1: unchanged, every open item in full
    assert cli.main(["show"]) == 0
    assert capsys.readouterr().out.count("\n") == 60


def test_memory_env_syncs_new_gates_and_shows_the_list(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    monkeypatch.setattr(ledger, "app_source", lambda *a, **k: "")

    class Gate:  # stands in for the submit gate's environment
        reports: list = []

        def execute(self, action, cwd="", *, timeout=None):
            if action["command"] == "submit":
                self.reports.append({"kind": "gate", "label": f"harness check {len(self.reports) + 1}", "passed": [{"id": "auth.me", "area": "Auth"}],
                                     "fails": [{"id": "ch.join", "area": "Channels", "msg": "x"}], "skipped": []})
                return {"output": "SUBMIT NOT ACCEPTED", "returncode": 1, "extra": {"harness_event": "submit_refused"}}
            return {"output": "", "returncode": 0}

    agent = SimpleNamespace(config=SimpleNamespace(memory_auto=True, output_path=str(tmp_path / "traj.json")),
                            extra_template_vars={"task": TASK}, cost=0.0)
    env = MemoryEnvironment(Gate(), agent)
    first = env.execute({"command": "ls"})["memory"]  # step 1 lists what to build (nothing checked yet)
    second = env.execute({"command": "ls"})["memory"]
    assert "none checked by the harness yet" in first and "Build next" in first and "Build next" not in second
    refused = env.execute({"command": "submit"})["memory"]
    assert "Harness check 1 failed in: Channels (ch.join)" in refused and "[failing: ch.join]" in refused
    assert (tmp_path / "memory_events.jsonl").read_text().count('"check_sync"') == 1
    env.execute({"command": "ls"})
    assert (tmp_path / "memory_events.jsonl").read_text().count('"check_sync"') == 1  # a gate is applied once


def test_v1_is_unchanged_without_the_switch(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    agent = SimpleNamespace(config=SimpleNamespace(output_path=None), extra_template_vars={"task": TASK}, cost=0.0)
    env = MemoryEnvironment(SimpleNamespace(execute=lambda *a, **k: {"output": ""}), agent)
    assert env.auto is False and env.every == 15
    text = env.execute({"command": "ls"})["memory"]
    assert "Open items (`mem show N` prints the full text):" in text and "Build next" not in text


def test_every_probe_area_maps_to_a_section_of_the_real_task():
    sections = list(dict.fromkeys(i["section"] for i in ledger.parse(REAL.read_text())))
    assert all(ledger.section_of(area, sections) for area in ledger.AREA_SECTION), sections
    assert ledger.section_of("Files", sections) == "Files"  # not "Profiles", which contains "files"
    assert ledger.section_of("Roles", sections) == ledger.section_of("Invitations", sections) == ledger.section_of("Groups", sections)


def test_live_checks_and_access_control_probes_reach_the_ledger(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    state = ledger.init(TASK, auto=True)
    sections = {i["section"] for i in state["items"]}
    assert "Channels" in sections and "Auth" in sections
    # a live check (running cluster, no kill tests): the access-control probe reopens the section whose rule it tests
    result = ledger.apply_check(state, "the harness check at step 30", [{"id": "auth.me", "area": "Auth"}],
                                [{"id": "acl.private_read", "area": "Access control"}], partial=True)
    assert result["fail"] == {"Channels": ["acl.private_read"]} and result["pass"] == ["Auth"]
    text = ledger.summary(state, "", full=True, auto=True)
    assert "confirmed by the harness check at step 30" in text and "The harness check at step 30 failed in: Channels (acl.private_read)" in text
    # a partial check cannot confirm Resilience
    before = dict(state["auto"])
    ledger.apply_check(state, "the harness check at step 40", [{"id": "res.redis", "area": "Resilience"}], [], partial=True)
    assert state["auto"] == before


def test_failing_probes_name_the_requirements_to_build_first(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    state = ledger.init(TASK, auto=True)
    target = next(i for i in state["items"] if i["routes"])  # a requirement that names a route
    method, path = target["routes"][0].split(" ", 1)
    probe_path = ledger.PARAM.sub("{some id}", path)  # probes write their own names for the path parameters
    failed = [{"id": "x.route", "area": target["section"], "msg": f"{method} {probe_path} by a non-member: expected 403, got 200"},
              {"id": "x.other", "area": target["section"], "msg": "no route in this message"}]
    result = ledger.apply_check(state, 1, [], failed)
    assert result["items"].get(str(target["n"])) == ["x.route"]
    first, why = ledger.next_items(state, "")[0]
    assert first["n"] == target["n"] and why == "probe failed here: x.route"
    assert f"  {target['n']}. " in ledger.summary(state, "", full=True, auto=True)


def test_route_names_are_compared_without_parameter_names():
    assert ledger.norm_routes("GET /api/channels/{dm channel id}/messages by a third user") == {"GET /api/channels/{}/messages"}
    assert ledger.norm_routes("`POST /api/files`, then `GET /api/files/{id}/download`.") == {"POST /api/files", "GET /api/files/{}/download"}


def test_memory_block_shows_the_restart_the_harness_saw_working(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    import types

    class Inner:
        config = types.SimpleNamespace(env={})
        restart_cmd = None

        def execute(self, action, cwd="", *, timeout=None):
            return {"output": "", "returncode": 0}

    inner = Inner()
    monkeypatch.setattr(ledger, "app_source", lambda *a, **k: "")
    agent = SimpleNamespace(config=SimpleNamespace(memory_auto=True, output_path=str(tmp_path / "traj.json")), extra_template_vars={"task": TASK}, cost=0.0)
    env = MemoryEnvironment(inner, agent)
    assert "Restart that worked" not in env.execute({"command": "ls"})["memory"]
    inner.restart_cmd = {"step": 12, "command": "cd /app && pkill -f server.py;\n  ./start.sh > /tmp/s.log 2>&1 &"}
    assert "Restart that worked (step 12): cd /app && pkill -f server.py; ./start.sh > /tmp/s.log 2>&1 &" in env.execute({"command": "ls"})["memory"]

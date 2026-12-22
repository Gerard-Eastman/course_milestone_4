"""Context compaction (milestone 4, improvement 4): what is sent to the model, and what is never touched."""

import copy
from types import SimpleNamespace

from minisweagent import compress
from minisweagent.agents.default import DefaultAgent
from minisweagent.compress import Compactor

MEMORY = "\n<memory>\nLedger: 3/76 requirements done.\nOpen: Auth 10-12\n</memory>"
CKPT = "\n<checkpoint>\nCheckpoint 4 saved (server.py).\n</checkpoint>"
STATUS = "\n<harness>\n[harness] time 4/50 min | cost $0.14/$3.00\n</harness>"


def obs(n, text=None, event=None, note=""):
    raw = text if text is not None else f"output {n} " + "x" * 2000 + f" end {n}"
    harness = f"\n<harness>\n{note}\n[harness] time 4/50 min | cost $0.14/$3.00\n</harness>" if note else STATUS
    extra = {"raw_output": raw, "returncode": 0, "exception_info": ""}
    if event:
        extra["harness_event"] = event
    return {"role": "user", "content": f"<returncode>0</returncode>\n<output>\n{raw}\n</output>{MEMORY}{CKPT}{harness}", "extra": extra}


def convo(n, special=None):
    special = special or {}
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "TASK " * 50}]
    for i in range(n):
        messages.append({"role": "assistant", "content": f"THOUGHT {i}\n```mswea_bash_command\ncat > f{i}.py <<EOF\n" + "code\n" * 50 + "EOF\n```"})
        messages.append(special.get(i) or obs(i))
    return messages


def test_only_the_newest_state_blocks_are_sent_and_nothing_is_mutated():
    messages = convo(5)
    original = copy.deepcopy(messages)
    sent = Compactor().view(messages)
    assert messages == original  # the trajectory keeps every message in full
    assert [m["role"] for m in sent] == [m["role"] for m in messages]
    observations = [m["content"] for m in sent[2:] if m["role"] == "user"]
    assert all("<memory>" not in c and "<checkpoint>" not in c and "[harness] time" not in c and "<harness>" not in c for c in observations[:-1])
    assert "<memory>" in observations[-1] and "<checkpoint>" in observations[-1] and "[harness] time" in observations[-1]
    assert all("x" * 2000 in c for c in observations)  # nothing is old enough to be masked yet
    assert [m for m in sent if m["role"] == "assistant"] == [m for m in messages if m["role"] == "assistant"]
    assert sent[:2] == messages[:2]


def test_old_outputs_are_masked_in_batches_and_actions_are_kept():
    comp = Compactor(keep=4, batch=3)
    messages = convo(7)  # 7 observations: not more than keep + batch, so nothing is masked
    assert comp.view(messages) and comp.masked_upto == 0
    messages = convo(8)
    sent = comp.view(messages)
    assert comp.masked_upto == 4  # all but the newest 4
    observations = [m["content"] for m in sent[2:] if m["role"] == "user"]
    for i, c in enumerate(observations):
        assert (("characters of this old output were removed" in c) and len(c) < 900) == (i < 4), i
        assert f"output {i}" in c  # the first line of a masked output stays
    assert f"end 0" in observations[0]  # and its last line
    assert [m for m in sent if m["role"] == "assistant"] == [m for m in messages if m["role"] == "assistant"]
    # the prefix is stable until the next batch: the provider's prompt cache keeps working
    again = comp.view(convo(10))
    assert comp.masked_upto == 4 and again[: 2 + 2 * 8 - 1] == sent[: 2 + 2 * 8 - 1]
    comp.view(convo(12))
    assert comp.masked_upto == 8


def test_the_newest_refusal_and_check_report_are_pinned():
    refusal = obs(1, "SUBMIT NOT ACCEPTED (harness check 1).\n" + "\n".join(f"FAIL probe.{k} [Area] expected 200, got 404" for k in range(40)), event="submit_refused")
    older = obs(0, "SUBMIT NOT ACCEPTED (harness check 0).\n" + "FAIL old " * 300, event="submit_refused")
    check = obs(2, "ok", event="harness_check", note="HARNESS CHECK ... 20 passed, 3 failed.\nFAIL x.y [Auth] expected 401")
    comp = Compactor(keep=2, batch=2)
    sent = comp.view(convo(12, {0: older, 1: refusal, 2: check}))
    observations = [m["content"] for m in sent[2:] if m["role"] == "user"]
    assert comp.masked_upto == 10
    assert "FAIL probe.39" in observations[1]  # the newest refusal: in full
    assert "FAIL old " * 300 not in observations[0] and "SUBMIT NOT ACCEPTED (harness check 0)" in observations[0]  # an older one: first lines only
    assert "FAIL x.y [Auth]" in observations[2] and "[harness] time" not in observations[2]  # the check report stays, the status line goes


def test_short_outputs_format_errors_and_exceptions():
    short = obs(0, "tiny")
    assert "tiny" in compress.masked(short) and "removed" not in compress.masked(short)
    rejected = {"role": "user", "content": "Format error: your reply contained 2 command block(s)\n" + "explanation " * 100, "extra": {"model_response": "..."}}
    assert compress.masked(rejected).startswith("Format error: your reply contained 2 command block(s)") and len(compress.masked(rejected)) < 400
    crashed = obs(0, "y" * 3000)
    crashed["extra"]["exception_info"] = "TimeoutExpired"
    assert compress.masked(crashed).startswith("<exception>TimeoutExpired</exception>\n<returncode>0</returncode>")


class _Model:
    def __init__(self):
        self.seen = []

    def query(self, messages):
        self.seen.append(messages)
        return {"role": "assistant", "content": "ok", "extra": {"actions": [], "cost": 0.01}}

    def format_message(self, **kw):
        return dict(kw)

    def format_observation_messages(self, message, outputs, template_vars=None):
        return []

    def get_template_vars(self):
        return {}

    def serialize(self):
        return {}


def _agent(**config):
    env = SimpleNamespace(execute=lambda *a, **k: {}, get_template_vars=lambda: {}, serialize=lambda: {})
    return DefaultAgent(_Model(), env, system_template="s", instance_template="t", **config)


def test_agent_sends_the_compacted_view_and_saves_the_full_messages():
    agent = _agent(compress_context=True)
    agent.messages = convo(3)
    agent.query()
    sent = agent.model.seen[0]
    assert sent[3]["content"] != agent.messages[3]["content"] and "<memory>" in agent.messages[3]["content"] and "<memory>" not in sent[3]["content"]
    assert agent.serialize()["info"]["compress"]["calls"] == 1 and 0 < agent.serialize()["info"]["compress"]["saved_fraction"] < 1


def test_agent_sends_everything_without_the_switch_and_when_compaction_fails(monkeypatch):
    agent = _agent()
    agent.messages = convo(3)
    agent.query()
    assert agent.model.seen[0][:6] == agent.messages[:6] and "compress" not in agent.serialize()["info"]
    broken = _agent(compress_context=True)
    broken.messages = convo(3)
    monkeypatch.setattr(broken.compactor, "view", lambda messages: 1 / 0)
    broken.query()
    assert broken.model.seen[0][:6] == broken.messages[:6]  # fails open


def test_relevant_lines_of_an_old_output_are_kept():
    """The idea of PACE without a model: how much of an old output stays depends on what the agent has to do next."""
    noise = "\n".join(f"INFO request {k} handled in 3 ms" for k in range(120))
    old = obs(0, f"starting test run\n{noise}\nTraceback (most recent call last):\n  File \"/app/server.py\", line 88, in download\nKeyError: 'uploader_id'\n{noise}\ndone")
    unrelated = obs(1, f"listing\n{noise}\nlast line")
    refusal = obs(2, "SUBMIT NOT ACCEPTED (harness check 1).\nFAIL acl.files [Access control] GET /api/files/{id}/download by a user who cannot read it: expected 403, got 200", event="submit_refused")
    comp = Compactor(keep=2, batch=2)
    sent = comp.view(convo(8, {0: old, 1: unrelated, 2: refusal}))
    first, second = sent[3]["content"], sent[5]["content"]
    assert "KeyError: 'uploader_id'" in first and "Traceback (most recent call last):" in first and "Lines kept from it:" in first
    assert 'line 88, in download' not in first  # one focus term and no error word: not enough to keep a line
    assert "INFO request 60" not in first and len(first) < 1300
    assert "Lines kept from it" not in second and "INFO request 60" not in second  # nothing relevant: head and tail only


def test_a_short_form_never_changes_once_it_is_made():
    comp = Compactor(keep=2, batch=2)
    noise = "\n".join(f"line {k}" for k in range(200))
    old = obs(0, f"start\n{noise}\nValueError: bad invitation code\n{noise}\nend")
    first = comp.view(convo(6, {0: old}))[3]["content"]
    later_report = obs(7, "HARNESS CHECK\nFAIL inv.accept [Invitations] POST /api/invitations/{code}/accept: expected 200, got 500", event="harness_check", note="x")
    again = comp.view(convo(12, {0: old, 7: later_report}))[3]["content"]
    assert first == again  # the focus moved on, the prefix did not


def test_focus_terms_come_from_the_harness_report_and_the_last_commands():
    messages = convo(3, {0: obs(0, "SUBMIT NOT ACCEPTED\nFAIL x [Files] GET /api/files/{id}/download: expected 403", event="submit_refused")})
    messages.append({"role": "assistant", "content": "THOUGHT\n```mswea_bash_command\nsed -n 1,40p /app/gateway.py\n```"})
    terms = compress.focus_terms(messages)
    assert {"files", "download", "gateway.py"} <= terms and "api" not in terms


def test_what_the_agent_read_from_the_spec_is_never_masked():
    """Rule 4: the spec is reference material. The output of running one of its checks is ordinary output."""
    messages = convo(40)
    long = "RULE " + "x" * 3000 + " END"
    for step, command in ((3, "sed -n '1,200p' /spec/roles/roles-1.md"), (5, "bash /spec/roles/checks/check_roles_1.sh 2>&1 | tail -20"), (7, "cat /app/server.py")):
        i = 2 + 2 * step  # the assistant message of that step; its observation follows
        messages[i] = {"role": "assistant", "content": f"THOUGHT: x\n```mswea_bash_command\n{command}\n```", "extra": {"actions": [{"command": command}]}}
        messages[i + 1] = obs(step, long)
    c = Compactor()
    sent = c.view(messages)
    spec_read, check_run, app_read = (sent[2 + 2 * s + 1]["content"] for s in (3, 5, 7))
    assert long in spec_read and "characters of this old output were removed" not in spec_read
    assert long not in check_run and "characters of this old output were removed" in check_run
    assert long not in app_read
    assert c.stats()["reference_observations"] == 1


def test_which_commands_read_the_spec():
    reads = compress.reads_reference
    assert reads("cat /spec/README.md") and reads("grep -n -A90 'C26' /spec/features/checks/check_features.py | head -220")
    assert reads("sed -n '1,80p' /spec/clients/checks/check_clients_8.sh")
    for command in ("bash /spec/clients/checks/check_clients_4.sh 2>&1 | tail -20", "cd /app && bash /spec/roles/checks/check_roles_1.sh",
                    "CHECK_FEEDBACK=verbose bash /spec/roles/checks/check_roles_1.sh", "timeout 25 bash /spec/cluster/checks/check_cluster_3.sh", "cat /app/server.py"):
        assert not reads(command)

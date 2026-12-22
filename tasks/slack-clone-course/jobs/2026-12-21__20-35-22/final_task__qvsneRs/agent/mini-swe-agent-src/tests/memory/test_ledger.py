from pathlib import Path

import pytest

from minisweagent.memory import cli, ledger

TASK = """## Caution
- not a requirement
## Overview

Build it at `/app`.

## API contract
### Auth
- `POST /api/auth/register` — body `{username}`.
- `GET /api/auth/me` — returns `200 {user}`.
### Buttons
- **Roles** are pinned:
  - `primary` — green
"""


def test_parse_items_sections_and_routes():
    items = ledger.parse(TASK)
    assert [(i["n"], i["section"]) for i in items] == [(1, "Overview"), (2, "Auth"), (3, "Auth"), (4, "Buttons")]
    assert items[1]["routes"] == ["POST /api/auth/register"]
    assert items[3]["text"].endswith("`primary` — green")


@pytest.mark.parametrize(
    ("route", "found"),
    [
        ("POST /api/channels/{id}/join", True),
        ("GET /api/messages/{id}/replies", True),
        ("POST /api/channels/{id}/leave", False),
        ("POST /api/channels/{id}/archive", True),
        ("POST /api/channels/{id}/unarchive", True),
        ("GET /api/auth/me", False),
    ],
)
def test_route_in_code(route, found):
    source = 'add_post("/api/channels/{cid}/join", h)\nr"/api/messages/(\\d+)/replies"\nre.match(r"/api/channels/([^/]+)/(archive|unarchive)$", p)'
    assert ledger.route_in_code(route, source) is found


def test_cli_and_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "HOME", tmp_path)
    monkeypatch.setattr(ledger, "STATE", tmp_path / "ledger.json")
    ledger.init(TASK)
    assert cli.main(["done", "1-2", "Buttons"]) == 0
    assert cli.main(["skip", "3"]) == 0
    assert cli.main(["note", "nodes", "on 8000"]) == 0
    assert cli.main(["done", "zzz"]) == 1
    state = ledger.load()
    assert state["status"] == {"1": "done", "2": "done", "4": "done", "3": "skip"}
    text = ledger.summary(state, source="", full=True)
    assert "3/4 requirements done, 1 skipped, 0 open" in text
    assert "Marked done but its route is not in /app: 2" in text
    assert "Notes: nodes on 8000" in text
    assert cli.main(["todo", "2"]) == 0
    assert "Open: Auth 2" in ledger.summary(ledger.load(), source='"/api/auth/register"', full=False)


def test_real_instruction_parses():
    task = Path(__file__).parents[3] / "tasks/slack-clone-course/course-staff-files/final_task/instruction.md"
    items = ledger.parse(task.read_text())
    assert len(items) > 60
    assert items[0]["section"] == "Overview"
    assert all(i["section"] != "Caution and instructions to the LLM agent" for i in items)

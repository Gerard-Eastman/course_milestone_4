"""The requirement ledger: the task's contract split into numbered items, with a status per item.

State lives in one JSON file outside /app, so it survives restarts of the app and is never graded:
  {"items": [{"n", "section", "text", "routes"}], "status": {"<n>": "done"|"skip"}, "notes": [...]}
The `mem` command (cli.py) changes the status and notes; the harness side (__init__.py) reads the
file after every command and shows a short summary.

With `memory_auto` on, the harness also writes "auto" ({"<n>": "pass"|"fail"}) and "check" (the last
harness check: its number and the failing probes per section) after every harness check: a section
whose probes all passed counts as done, one with a failing probe is open again, whatever `mem` said.
"""

import json
import os
import re
from pathlib import Path

HOME = Path("/tmp/memory")
STATE = HOME / "ledger.json"
FIRST_SECTION = "## Overview"
ROUTE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/api/[^\s`?]+)")
MAX_NOTES = 8


def parse(task: str) -> list[dict]:
    """One item per top-level bullet (nested bullets join their parent) and per Overview paragraph."""
    start = task.find(FIRST_SECTION)
    lines = task[start:].splitlines() if start >= 0 else []
    items: list[dict] = []
    section, overview = "", False
    for line in lines:
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            overview = line.startswith(FIRST_SECTION)
            continue
        if line.startswith("- ") or (overview and line.strip()):
            items.append({"section": section, "text": line.removeprefix("- ").strip()})
        elif line.startswith(("  ", "\t")) and line.strip() and items:
            items[-1]["text"] += " " + line.strip().removeprefix("- ")
    for n, item in enumerate(items, 1):
        item["n"] = n
        item["routes"] = [f"{m} {p}" for m, p in ROUTE.findall(item["text"])]
    return items


def load() -> dict:
    return json.loads(STATE.read_text())


def save(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(STATE)


def init(task: str, auto: bool = False) -> dict:
    HOME.mkdir(parents=True, exist_ok=True)
    if not STATE.exists():
        save({"items": parse(task), "status": {}, "notes": [], **({"mode": "auto"} if auto else {})})
    return load()


def route_in_code(route: str, source: str) -> bool:
    """True if the route's fixed path segments appear in the app source, in order (ids are wildcards)."""
    parts = [p for p in route.split(" ", 1)[1].strip("/").split("/") if p and not p.startswith("{")]
    # literal segments in order on one line; ids, groups like (archive|unarchive) and separators may sit between
    pattern = r"[^\n]{0,40}?".join(re.escape(p) for p in parts)
    return re.search(pattern, source) is not None


def app_source(root: Path = Path("/app"), limit: int = 3_000_000) -> str:
    """All text the app is made of (skipping data, venvs and big files), for route_in_code."""
    chunks, total = [], 0
    skip = {"data", "venv", ".venv", "node_modules", "__pycache__", ".git", "site-packages"}
    suffixes = {".py", ".js", ".mjs", ".ts", ".html", ".go", ".rs", ".rb", ".sh", ".lua"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip and not d.startswith("."))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix not in suffixes or not path.is_file():
                continue
            if (size := path.stat().st_size) > 2_000_000 or total + size > limit:
                continue
            chunks.append(path.read_text(errors="ignore"))
            total += size
    return "\n".join(chunks)


def effective(state: dict, item: dict) -> str:
    """"done", "skip" or "open": the agent's mark, overruled by the last harness check where it has evidence."""
    n = str(item["n"])
    manual, auto = state["status"].get(n), state.get("auto", {}).get(n)
    if manual == "skip":
        return "skip"
    if auto == "fail":
        return "open"
    return "done" if manual == "done" or auto == "pass" else "open"


def open_items(state: dict) -> list[dict]:
    return [i for i in state["items"] if effective(state, i) == "open"]


# Probe areas of the submit gate (verify/probes.py) -> the task section they test (matched by substring).
AREA_SECTION = {"Health": "Health", "Auth": "Auth", "Profiles": "Profiles", "Workspaces": "Workspaces",
                "Roles": "roles", "Invitations": "invitations", "Groups": "groups", "Channels": "Channels",
                "Messages": "Messages", "Mentions": "mentions", "Slash commands": "slash", "Read state": "read state",
                "Search": "Search", "DMs": "DMs", "Files": "Files", "WebSocket": "WebSocket",
                "IRC gateway": "IRC gateway", "Frontend hooks": "Frontend hooks", "Resilience": "Resilience",
                "Performance": "Performance"}


# The access-control probes (milestone 4) test a rule of another section each.
ACL_AREA = {"acl.no_token": "Auth", "acl.private_read": "Channels", "acl.outsider_read": "Workspaces", "acl.dm_read": "DMs",
            "acl.search": "Search", "acl.files": "Files", "acl.deleted": "Messages", "acl.write": "Messages",
            "acl.ws": "WebSocket", "acl.irc": "IRC gateway"}


def section_of(area: str, sections: list[str]) -> str | None:
    """The section a probe area tests: the section of that exact name, else the first one containing it
    ("Files" must not land in "Profiles")."""
    key = AREA_SECTION.get(area, area).lower()
    exact = next((s for s in sections if s.lower() == key), None)
    return exact or next((s for s in sections if key in s.lower()), None)


PARAM = re.compile(r"\{[^}]*\}")


def norm_routes(text: str) -> set[str]:
    """The API routes a text names, with every path parameter written as {} ("GET /api/files/{}/download")."""
    return {f"{m} {p.rstrip('.,:;)')}" for m, p in ROUTE.findall(PARAM.sub("{}", text))}


def apply_check(state: dict, number: int | str, passed: list[dict], failed: list[dict], partial: bool = False) -> dict:
    """Mark every section the check tested: all its probes passed -> its items pass, one failed -> they fail.

    `passed` and `failed` are probe results {"id", "area"}. Sections no probe tests keep their marks.
    `number` is the submit gate's check number, or a label for a check of another kind. A `partial` check
    (the running cluster, without the kill tests) cannot confirm the Resilience section.
    Returns {"pass": [sections], "fail": {section: [probe ids]}}."""
    sections = list(dict.fromkeys(i["section"] for i in state["items"]))
    fails: dict[str, list[str]] = {}
    tested: set[str] = set()
    area = lambda r: ACL_AREA.get(r["id"], r["area"])  # noqa: E731
    for r in failed:
        if (sec := section_of(area(r), sections)) is not None:
            fails.setdefault(sec, []).append(r["id"])
    for r in passed:
        if partial and r["area"] == "Resilience":
            continue
        if (sec := section_of(area(r), sections)) is not None:
            tested.add(sec)
    auto = state.setdefault("auto", {})
    for i in state["items"]:
        if i["section"] in fails:
            auto[str(i["n"])] = "fail"
        elif i["section"] in tested:
            auto[str(i["n"])] = "pass"
    # the requirements a failing probe names: its message quotes the route it called
    named: dict[str, list[str]] = {}
    for r in failed:
        routes = norm_routes(r.get("msg", ""))
        for i in state["items"] if routes else []:
            if i["section"] in fails and routes & norm_routes(i["text"]):
                named.setdefault(str(i["n"]), []).append(r["id"])
    label = number if isinstance(number, str) else f"harness check {number}"
    result = {"number": number, "label": label, "pass": sorted(tested - set(fails)), "fail": fails, "items": named}
    if tested or fails or "check" not in state:  # a check that could test nothing (the cluster did not start) keeps the last result
        state["check"] = result
    return result


def next_items(state: dict, source: str, k: int = 5) -> list[tuple[dict, str]]:
    """The open items to build next: requirements whose route a failing probe called, then the rest of the
    sections the last check failed, then routes not in the code, then everything else."""
    failing = state.get("check", {}).get("fail", {})
    named = state.get("check", {}).get("items", {})
    ranked = []
    for i in open_items(state):
        if str(i["n"]) in named:  # a failing probe called this requirement's route
            ranked.append((-1, i["n"], i, "probe failed here: " + ", ".join(dict.fromkeys(named[str(i["n"])]))))
        elif i["section"] in failing:
            ranked.append((0, i["n"], i, "failing: " + ", ".join(failing[i["section"]][:3])))
        elif missing_routes(i, source):
            ranked.append((1, i["n"], i, "route not in code"))
        else:
            ranked.append((2, i["n"], i, ""))
    return [(i, why) for _, _, i, why in sorted(ranked, key=lambda t: t[:2])[:k]]


def missing_routes(item: dict, source: str) -> list[str]:
    return [r for r in item["routes"] if not route_in_code(r, source)]


def short(text: str, width: int = 90) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def summary(state: dict, source: str, full: bool, auto: bool = False) -> str:
    """The text shown after a command: a one-line count, the open sections and, if `full`, every open item
    (with `auto`: the last harness check and the next items to build instead of every open item)."""
    if auto:
        return _summary_auto(state, source, full)
    items, status = state["items"], state["status"]
    opened = open_items(state)
    done = sum(v == "done" for v in status.values())
    skipped = sum(v == "skip" for v in status.values())
    no_code = [i for i in opened if missing_routes(i, source)]
    lines = [f"Ledger: {done}/{len(items)} requirements done, {skipped} skipped, {len(opened)} open"
             f" ({len(no_code)} open items name a route that is not in /app yet)."]
    if opened:
        sections: dict[str, list[int]] = {}
        for i in opened:
            sections.setdefault(i["section"], []).append(i["n"])
        lines.append("Open: " + "; ".join(f"{s} {_ranges(ns)}" for s, ns in sections.items()))
        if full:
            lines.append("Open items (`mem show N` prints the full text):")
            lines += [f"  {i['n']}. {short(i['text'])}" + ("  [route not in code]" if i in no_code else "") for i in opened]
    unbuilt = [i["n"] for i in items if status.get(str(i["n"])) == "done" and missing_routes(i, source)]
    if unbuilt:
        lines.append(f"Marked done but its route is not in /app: {_ranges(unbuilt)} (check, then `mem todo` them if needed).")
    if state["notes"]:
        lines.append("Notes: " + " | ".join(state["notes"][-MAX_NOTES:]))
    return "\n".join(lines)


def _summary_auto(state: dict, source: str, full: bool) -> str:
    items = state["items"]
    marks = [effective(state, i) for i in items]
    opened = [i for i, m in zip(items, marks) if m == "open"]
    no_code = [i for i in opened if missing_routes(i, source)]
    verified = sum(state.get("auto", {}).get(str(i["n"])) == "pass" for i in items)
    check = state.get("check")
    lines = [f"Ledger: {marks.count('done')}/{len(items)} requirements done"
             + (f" ({verified} confirmed by {_label(check)})" if check else " (none checked by the harness yet)")
             + f", {marks.count('skip')} skipped, {len(opened)} open ({len(no_code)} name a route that is not in /app yet)."]
    if check and check["fail"]:
        lines.append(f"{_label(check)[0].upper()}{_label(check)[1:]} failed in: " + "; ".join(f"{s} ({', '.join(ids[:3])})" for s, ids in check["fail"].items()))
    if opened:
        sections: dict[str, list[int]] = {}
        for i in opened:
            sections.setdefault(i["section"], []).append(i["n"])
        lines.append("Open: " + "; ".join(f"{s} {_ranges(ns)}" for s, ns in sections.items()))
        if full:
            lines.append("Build next (`mem show N` prints the full text):")
            lines += [f"  {i['n']}. {short(i['text'], 80)}" + (f"  [{why}]" if why else "") for i, why in next_items(state, source)]
    if state["notes"]:
        lines.append("Notes: " + " | ".join(state["notes"][-MAX_NOTES:]))
    return "\n".join(lines)


def _label(check: dict) -> str:
    return check.get("label") or f"harness check {check['number']}"


def _ranges(ns: list[int]) -> str:
    out, start = [], ns[0]
    for a, b in zip(ns, ns[1:] + [None]):
        if b != a + 1:
            out.append(str(start) if start == a else f"{start}-{a}")
            start = b
    return ",".join(out)

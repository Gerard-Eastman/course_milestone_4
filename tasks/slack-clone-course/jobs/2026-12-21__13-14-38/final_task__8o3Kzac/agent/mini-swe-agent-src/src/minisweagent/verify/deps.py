#!/usr/bin/env python3
"""Static dependency check, run by the harness with the app's own Python interpreter.

The task says the grader installs only /app/requirements.txt into a fresh container before it
runs /app/start.sh. This script reports where that would differ from the agent's container:

    deps.py --snapshot base.json          record the packages the image ships with
    deps.py --check --base base.json      print {"fails": [{"id", "area", "msg"}]}

Standard library only; it never installs or changes anything.
"""

import argparse
import ast
import json
import os
import re
import sys
from importlib import metadata
from pathlib import Path

APP = Path("/app")
SKIP_DIRS = {"data", "venv", ".venv", "node_modules", "__pycache__", ".git", "tests", "test"}


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def installed() -> dict[str, metadata.Distribution]:
    return {norm(d.metadata["Name"]): d for d in metadata.distributions() if d.metadata["Name"]}


def requirement_names(text: str) -> list[str]:
    names = []
    for line in text.splitlines():
        line = line.split(" #")[0].strip()
        if not line or line.startswith(("#", "-")) or "://" in line or line.startswith((".", "/")):
            continue
        if m := re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line):
            names.append(m.group(0))
    return names


def closure(names: list[str], dists: dict[str, metadata.Distribution]) -> set[str]:
    seen, todo = set(), [norm(n) for n in names]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for req in (dists[name].requires or []) if name in dists else []:
            if "extra ==" not in req and (m := re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", req)):
                todo.append(norm(m.group(0)))
    return seen


def app_imports() -> dict[str, str]:
    """Top-level module name -> first file under /app that imports it (test files are ignored)."""
    found: dict[str, str] = {}
    for cur, dirs, files in os.walk(APP):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in sorted(files):
            if not name.endswith(".py") or name.startswith("test") or name.endswith("_test.py"):
                continue
            path = Path(cur) / name
            try:
                tree = ast.parse(path.read_text(errors="replace"))
            except (SyntaxError, ValueError, OSError):
                continue
            for node in ast.walk(tree):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else []
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    mods = [node.module]
                for mod in mods:
                    found.setdefault(mod.split(".")[0], str(path))
    return found


def check(base: set[str]) -> list[dict]:
    fails = []
    dists = installed()
    req_file = APP / "requirements.txt"
    reqs = requirement_names(req_file.read_text(errors="replace")) if req_file.is_file() else []
    stdlib = set(sys.stdlib_module_names)
    for name in reqs:
        if norm(name) in dists:
            continue
        if name in stdlib or name.replace("-", "_") in stdlib:
            msg = f"remove '{name}' from /app/requirements.txt: it is a Python standard-library module, not a pip package, so the grader's `pip install -r /app/requirements.txt` fails on that line and installs nothing."
            fails.append({"id": f"deps.requirement:{norm(name)}", "area": "Dependencies", "msg": msg})
    allowed = base | closure(reqs, dists)
    local = {p.stem for p in APP.rglob("*.py")} | {p.name for p in APP.rglob("*") if p.is_dir()}
    by_module = metadata.packages_distributions()
    for mod, path in sorted(app_imports().items()):
        owners = [norm(d) for d in by_module.get(mod, [])]
        if mod in stdlib or mod in local or not owners or any(o in allowed for o in owners):
            continue
        dist = dists[owners[0]]
        line = f"{dist.metadata['Name']}=={dist.version}"
        fails.append(
            {
                "id": f"deps.unlisted:{owners[0]}",
                "area": "Dependencies",
                "msg": f"add '{line}' to /app/requirements.txt: {path} imports '{mod}', which was installed by hand in this container. The grader installs only /app/requirements.txt into a fresh container, so the import fails there.",
            }
        )
    return fails


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", default="")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--base", default="")
    args = ap.parse_args()
    if args.snapshot:
        Path(args.snapshot).write_text(json.dumps(sorted(installed())))
        return 0
    base = set(json.loads(Path(args.base).read_text())) if args.base and Path(args.base).is_file() else set(installed())
    print(json.dumps({"fails": check(base)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

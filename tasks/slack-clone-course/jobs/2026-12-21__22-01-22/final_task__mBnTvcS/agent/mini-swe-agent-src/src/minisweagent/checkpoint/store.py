"""Checkpoints of /app's source files, kept in /tmp/checkpoints (outside /app, never graded).

A checkpoint is a copy of every source file under /app (code, scripts, HTML/JS/CSS, config and
requirements*.txt). Data dirs, venvs, logs, databases, JSON and other text files are never copied or
touched, since apps often keep their data in them. `index.json` lists them:
  {"next": int, "checkpoints": [{"n", "step", "kind", "label", "gate", "gate_pass", "fingerprint", "files"}]}
kind is "auto" (the code changed), "gate" (a harness check ran on this code), "manual" (`ckpt save`)
or "backup" (the code just before a restore). Only the oldest "auto" ones are ever dropped.
"""

import difflib
import hashlib
import json
import shutil
import time
from pathlib import Path

if __package__:
    from minisweagent.verify import cluster
else:  # run by the `ckpt` command from a copy in /tmp/checkpoints/bin
    import cluster

APP = cluster.APP
HOME = Path("/tmp/checkpoints")
INDEX = HOME / "index.json"
MAX_AUTO = 40
MAX_BYTES = 5_000_000
DIFF_LINES = 250


def is_code(f: Path) -> bool:
    """Source files only. JSON and text files are often the app's own data (e.g. /app/state.json),
    so they are left alone, except requirements*.txt."""
    if f.suffix not in cluster.SOURCE or f.suffix == ".json":
        return False
    return f.suffix != ".txt" or f.name.startswith("requirements")


def source_files() -> list[Path]:
    out = []
    for f in cluster.code_files():
        try:
            if is_code(f) and f.stat().st_size < MAX_BYTES:
                out.append(f)
        except OSError:
            pass
    return out


def fingerprint() -> str:
    """Hash of the checkpointed files (path, mode, content)."""
    h = hashlib.sha1()
    for f in source_files():
        try:
            h.update(f"{f.relative_to(APP)}\0{f.stat().st_mode}\0".encode() + f.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:16]


def load() -> dict:
    return json.loads(INDEX.read_text()) if INDEX.exists() else {"next": 1, "checkpoints": []}


def save(index: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = INDEX.with_suffix(".tmp")
    tmp.write_text(json.dumps(index))
    tmp.replace(INDEX)


def find(index: dict, n: int) -> dict | None:
    return next((c for c in index["checkpoints"] if c["n"] == n), None)


def by_fingerprint(index: dict, fp: str) -> dict | None:
    return next((c for c in reversed(index["checkpoints"]) if c["fingerprint"] == fp), None)


def snapshot(step: int | None, kind: str, label: str = "") -> dict:
    index = load()
    n = index["next"]
    fp = fingerprint()
    files = []
    for f in source_files():
        rel = f.relative_to(APP)
        dst = HOME / str(n) / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
        files.append(str(rel))
    entry = {"n": n, "step": step, "time": round(time.time()), "kind": kind, "label": label, "gate": None,
             "gate_pass": None, "fingerprint": fp, "files": files}
    index["next"] = n + 1
    index["checkpoints"].append(entry)
    autos = [c for c in index["checkpoints"] if c["kind"] == "auto"]
    for old in autos[: max(0, len(autos) - MAX_AUTO)]:
        shutil.rmtree(HOME / str(old["n"]), ignore_errors=True)
        index["checkpoints"].remove(old)
    save(index)
    return entry


def mark_gate(n: int, gate: int, gate_pass: int) -> None:
    index = load()
    if (c := find(index, n)) is not None:
        c["gate"], c["gate_pass"] = gate, gate_pass
        if c["kind"] == "auto":
            c["kind"] = "gate"
        save(index)


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def changed(a: dict | None, b: dict) -> list[str]:
    """Files that differ between checkpoints a and b (added, removed or edited)."""
    if a is None:
        return list(b["files"])
    names = sorted(set(a["files"]) | set(b["files"]))
    return [r for r in names if _read(HOME / str(a["n"]) / r) != _read(HOME / str(b["n"]) / r)]


def restore(n: int, step: int | None) -> tuple[dict, list[str], list[str]]:
    """Make /app's source files equal checkpoint n. The current code is saved first as a backup."""
    index = load()
    target = find(index, n)
    if target is None:
        raise KeyError(n)
    backup = snapshot(step, "backup", f"before restoring {n}")
    keep = set(target["files"])
    removed = []
    for f in source_files():
        if str(f.relative_to(APP)) not in keep:
            f.unlink()
            removed.append(str(f.relative_to(APP)))
    written = []
    for rel in target["files"]:
        src, dst = HOME / str(n) / rel, APP / rel
        if _read(dst) != _read(src) or (dst.exists() and dst.stat().st_mode != src.stat().st_mode):
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            written.append(rel)
    return backup, removed, written


def diff(n: int, stat: bool = False, only: list[str] | None = None, to: int | None = None) -> str:
    """Unified diff from checkpoint n to the current /app, or to checkpoint `to` (with stat: changed files
    with line counts)."""
    index = load()
    target = find(index, n)
    other = find(index, to) if to is not None else None
    if target is None or (to is not None and other is None):
        raise KeyError(n if target is None else to)
    current = set(other["files"]) if other else {str(f.relative_to(APP)) for f in source_files()}
    new_root, new_name = (HOME / str(to), f"checkpoint-{to}") if other else (APP, "/app")
    names = sorted(set(target["files"]) | current)
    if only:
        names = [r for r in names if any(o.strip("/") in r for o in only)]
    out = []
    for rel in names:
        old = _read(HOME / str(n) / rel) if rel in target["files"] else b""
        new = _read(new_root / rel) if rel in current else b""
        if old == new:
            continue
        a, b = (old or b"").decode(errors="replace").splitlines(), (new or b"").decode(errors="replace").splitlines()
        lines = list(difflib.unified_diff(a, b, f"checkpoint-{n}/{rel}", f"{new_name}/{rel}", n=2, lineterm=""))
        if stat:
            plus = sum(x.startswith("+") and not x.startswith("+++") for x in lines)
            minus = sum(x.startswith("-") and not x.startswith("---") for x in lines)
            state = "added" if rel not in target["files"] else "removed" if rel not in current else "edited"
            out.append(f"{rel}: {state}, +{plus} -{minus}")
        else:
            out += lines
    if not out:
        return f"{'Checkpoint ' + str(to) + ' is' if other else chr(47) + 'app' + chr(39) + 's source files are'} the same as checkpoint {n}."
    if len(out) > DIFF_LINES:
        out = out[:DIFF_LINES] + [f"... {len(out) - DIFF_LINES} more lines; narrow it with `ckpt diff {n}{' ' + str(to) if other else ''} FILE` or use --stat"]
    return "\n".join(out)


def describe(c: dict) -> str:
    what = {"auto": "code changed", "gate": "harness check", "manual": "saved by you", "backup": "backup"}.get(c["kind"], c["kind"])
    extra = f", check {c['gate']}: {c['gate_pass']} probes passed" if c["gate"] else ""
    label = f", {c['label']}" if c["label"] else ""
    step = f"step {c['step']}" if c["step"] is not None else "by hand"
    return f"{c['n']:>3}  {step:<9} {what}{extra}{label}  ({len(c['files'])} files)"

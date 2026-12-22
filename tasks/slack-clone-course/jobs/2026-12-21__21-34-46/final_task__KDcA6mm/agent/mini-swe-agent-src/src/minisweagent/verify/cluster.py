"""Process and file helpers for the harness checks (Linux only, standard library only).

The harness stops and starts the app's cluster by itself. It signals only PIDs that own one of the
cluster ports, their parent chain and children, and processes with the exact command line of one of
those (supervisor loops left by an earlier start). The harness process, its ancestors, PID 1 and
PID 1's session are always excluded.
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

APP = Path("/app")
NODE_PORTS = (8000, 8001, 8002)
PORTS = (*NODE_PORTS, 6379, 6667)
# task.toml leaves these out of the graded copy of /app, so a clean replay must not see them either
ASIDE_DIRS = {"data", "venv", ".venv", "node_modules"}
ASIDE_SUFFIXES = (".rdb",)
SKIP_DIRS = ASIDE_DIRS | {"__pycache__", ".git"}
VOLATILE = (".log", ".rdb", ".db", ".sqlite", ".sqlite3", "-wal", "-shm", "-journal", ".pid", ".pyc", ".sock", ".tmp", ".timer_start")


def listeners() -> dict[int, set[int]]:
    """Map each cluster port to the PIDs listening on it."""
    out = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
    found: dict[int, set[int]] = {}
    for line in out.splitlines():
        cols = line.split()
        port = cols[3].rsplit(":", 1)[-1] if len(cols) >= 4 else ""
        if port.isdigit() and int(port) in PORTS:
            found.setdefault(int(port), set()).update(int(x) for x in re.findall(r"pid=(\d+)", line))
    return found


def node_pids() -> frozenset[int]:
    found = listeners()
    return frozenset().union(*(found.get(p, set()) for p in NODE_PORTS))


def proc_table() -> dict[int, tuple[int, int]]:
    """pid -> (ppid, start time in clock ticks)."""
    table = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
                table[int(entry.name)] = (int(fields[1]), int(fields[19]))
            except (OSError, IndexError, ValueError):
                pass
    return table


def protected(table: dict[int, tuple[int, int]]) -> set[int]:
    keep, cur = {0, 1}, os.getpid()
    while cur not in keep:
        keep.add(cur)
        cur = table.get(cur, (1, 0))[0]
    return keep


def _kill(pids, sig) -> None:
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _cmdline(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return ""


def _in_init_session(pid: int) -> bool:
    """True for the container's own process chain (PID 1 and what it started), which must never be signalled."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[3] == "1"
    except (OSError, IndexError):
        return True


def leftovers(table: dict[int, tuple[int, int]], keep: set[int], seen: set[str]) -> set[int]:
    """Processes with the command line of one already stopped: supervisor loops of an earlier start of the cluster."""
    return {pid for pid in table if pid not in keep and _cmdline(pid) in seen and not _in_init_session(pid)} if seen else set()


def stop_cluster(timeout: float = 15.0, quiet: float = 1.5) -> bool:
    """Stop whatever serves the cluster ports. Returns True once all of them are free and stay free.

    An agent that restarts its cluster by killing only the node processes leaves supervisor loops of earlier
    starts behind. They own no port while they wait, and take the ports back a second later. So a process with
    the same command line as one stopped here is stopped too, and after a kill the ports must stay free for
    `quiet` seconds.
    """
    end = time.time() + timeout
    first, free_since, seen = True, None, set()
    while True:
        table = proc_table()
        keep = protected(table)
        owners = set().union(*listeners().values()) - keep
        owners |= leftovers(table, keep, seen)
        if not owners:
            if first or time.time() > end or time.time() - (free_since := free_since or time.time()) >= quiet:
                return True
            time.sleep(0.3)
            continue
        free_since = None
        if time.time() > end:
            return False
        roots = set()
        for pid in owners:  # the top of each owner's parent chain is its supervisor (e.g. start.sh)
            while (parent := table.get(pid, (1, 0))[0]) not in keep and parent in table:
                pid = parent
            roots.add(pid)
        children: dict[int, list[int]] = {}
        for pid, (ppid, _) in table.items():
            children.setdefault(ppid, []).append(pid)
        tree, todo = set(), list(roots)
        while todo:
            pid = todo.pop()
            if pid not in tree and pid not in keep:
                tree.add(pid)
                todo.extend(children.get(pid, []))
        seen |= {c for c in map(_cmdline, tree) if " " in c and not c.startswith("sleep ")}  # `sh` or `sleep 1` names nothing
        if first:
            _kill(roots, signal.SIGTERM)
            time.sleep(0.5)
            first = False
        _kill(roots, signal.SIGKILL)
        _kill(tree - roots, signal.SIGKILL)
        time.sleep(0.3)


def start_cluster(env: dict[str, str], log: Path) -> subprocess.Popen | None:
    """Run /app/start.sh the way the task says the verifier does. None if it cannot be executed."""
    script = APP / "start.sh"
    cmd = [str(script)] if os.access(script, os.X_OK) else ["sh", str(script)]
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as out:
        for attempt in (cmd, ["sh", str(script)]):  # like a shell, fall back to sh when the file has no shebang
            try:
                return subprocess.Popen(attempt, cwd=APP, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as e:
                out.write(f"could not execute {' '.join(attempt)}: {e}\n".encode())
        return None


def health(port: int, timeout: float = 1.5) -> dict | None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/api/health")
        r = conn.getresponse()
        body = json.loads(r.read().decode("utf-8", "replace"))
        return body if r.status == 200 and isinstance(body, dict) else None
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def healthy_ports(timeout: float = 1.5) -> list[int]:
    return [p for p in NODE_PORTS if (health(p, timeout) or {}).get("status") == "ok"]


def wait_healthy(timeout: float, proc: subprocess.Popen | None = None) -> list[int]:
    """Poll until all three nodes answer /api/health (or the timeout / start.sh exits and nothing is up)."""
    end = time.time() + timeout
    while True:
        up = healthy_ports(1.0)
        if len(up) == len(NODE_PORTS) or time.time() > end:
            return up
        if proc is not None and proc.poll() is not None and not up and time.time() > end - timeout + 3:
            return up
        time.sleep(0.5)


def _aside_root() -> Path:
    dev = APP.stat().st_dev
    for cand in ("/tmp/harness/aside", "/var/tmp/harness-aside", "/.harness-aside"):
        p = Path(cand)
        try:
            p.mkdir(parents=True, exist_ok=True)
            if p.stat().st_dev == dev:
                return p
        except OSError:
            pass
    return Path("/tmp/harness/aside")


def move_aside(tag: str) -> list[tuple[Path, Path]]:
    """Move everything the grader's copy of /app would lack out of /app. Returns (original, parked) pairs."""
    root = _aside_root() / tag
    root.mkdir(parents=True, exist_ok=True)
    moved = []
    for cur, dirs, files in os.walk(APP):
        for name in [d for d in dirs if d in ASIDE_DIRS] + [f for f in files if f.endswith(ASIDE_SUFFIXES)]:
            src = Path(cur) / name
            dst = root / f"{len(moved)}-{name}"
            shutil.move(src, dst)
            moved.append((src, dst))
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    (APP / "data").mkdir(exist_ok=True)  # the image ships an empty /app/data
    return moved


def restore(moved: list[tuple[Path, Path]]) -> None:
    for src, dst in reversed(moved):
        if not dst.exists():
            continue
        for _ in range(3):  # whatever the replay created in its place goes away
            if src.is_dir() and not src.is_symlink():
                shutil.rmtree(src, ignore_errors=True)
            elif src.exists():
                src.unlink()
            if not src.exists():
                break
            time.sleep(0.3)
        if src.exists():
            raise OSError(f"cannot restore {src}: something keeps recreating it; the original is kept at {dst}")
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(dst, src)


def code_files() -> list[Path]:
    files = []
    for cur, dirs, names in os.walk(APP):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        files += [Path(cur) / n for n in names if not n.endswith(VOLATILE) and n != "timer.sh"]
    return sorted(files)


SOURCE = (".py", ".sh", ".html", ".js", ".css", ".sql", ".txt", ".json", ".toml", ".yaml", ".yml", ".cfg", ".ini", ".conf")


def fingerprint() -> str:
    """Hash of the source files under /app (path, mode, content); data, logs and uploads are ignored."""
    h = hashlib.sha1()
    for f in code_files():
        try:
            if f.suffix in SOURCE and f.stat().st_size < 5_000_000:
                h.update(f"{f}\0{f.stat().st_mode}\0".encode() + f.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:16]


def kill_group(proc: subprocess.Popen | None) -> None:
    """Kill a start.sh the harness launched itself (it runs in its own session)."""
    if proc is not None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def container_age() -> float | None:
    """Seconds since PID 1 started: the clock /app/timer.sh shows to the agent."""
    try:
        ticks = int(Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19])
        return float(Path("/proc/uptime").read_text().split()[0]) - ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return None


def tail(path: Path, chars: int = 300) -> str:
    try:
        text = path.read_text(errors="replace").strip()
    except OSError:
        return ""
    return re.sub(r"\s*\n\s*", " | ", text[-chars:])

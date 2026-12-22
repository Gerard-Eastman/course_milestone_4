"""Shared library for the PASS/FAIL checks (M1 A/B, M2 C/D/E). Stdlib only; `websockets` is imported lazily.

M2: what the agent sees is decided by common/run_checks.py (testing mode CHECK_FEEDBACK from each checks/lib.sh:
score_only = only the RESULT line; verbose = FAIL/SKIP lines + RESULT; HINT lines are never shown). The Reporter
below prints as in M1; run_checks.py filters it. -v / --rules / CHECK_RULES below are for our own tools only.

Import it from a component check (checks/<component>/check_<component>.py, packaged as
/spec/<component>/checks/check_<component>.py with this file in /spec/common/):

    import os, sys
    _D = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                             if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
    from lib import *  # noqa: F401,F403

The agent-facing bash wrappers (written by the packaging script) run the check .py files through
common/run_checks.py: one 27 s budget, one cluster health/restart step, one combined RESULT line.

Skeleton of a check:

    rep = Reporter("roles", rules="R1-R11,M0-1-M0-4,A1-A40")   # rules = the ids this script reports on
    ensure_cluster(rep)                                         # health, auto-restart on stale code, or FAIL M0 + exit
    tok, user = register("own")                                 # raises CheckError on failure
    if rep.want("A12"):
        r = call("PATCH", f"/api/workspaces/{slug}/members/{uid}", {"role": "member"}, token=tok, node=1)
        rep.expect("A12", "admin cannot demote another admin", r, 403)
    rep.finish()                                                # RESULT line; exit 0 iff 0 failed and 0 skipped

Environment:
    CHECK_PORT_BASE (8000)  nodes are 127.0.0.1:BASE, BASE+1, BASE+2
    CHECK_DEADLINE (25)     seconds from process start; then unreported rules -> SKIP "deadline" and RESULT
    CHECK_VERBOSE=1 or -v   also print PASS lines (default: only FAIL/SKIP lines + RESULT)
    CHECK_MAX_FAIL_LINES (25)  quiet mode: FAIL lines after this many are hidden and named in one HINT line;
                            a detail already printed for another rule is shortened to "same failure as <rid>";
                            rules that never ran are grouped into one "SKIP <ids> (<n> rules): <reason>" line
    CHECK_RULES             same as --rules (the CLI flag wins)
    CHECK_NO_RESTART=1      ensure_cluster never runs restart.sh (always set this on the Mac)
    APP_DIR (/app)          where ensure_cluster looks for *.py / *.sql / start.sh newer than CHECK_MARKER
    CHECK_MARKER (/tmp/spec_cluster_started), CHECK_START_LOG (/tmp/start.log)
    CHECK_RESTART_ANY_OS=1  test only: allow restart.sh off Linux
    CHECK_SCOPE             (read by the component checks) rule ids whose endpoints exist so far; unset = all
    CHECK_KILL_TEST=0       (check_roles) M0-4 only checks health instead of kill -9 + respawn
    CHECK_STATUS_FILE       (set by run_checks.py) the final {rule id: pass|fail|skip} is also written there as JSON
"""
import http.client
import itertools
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
from urllib.parse import quote

__all__ = [
    "PORT_BASE", "NODES", "PORTS", "APP_DIR", "DEADLINE", "PASSWORD", "CheckError", "Resp",
    "call", "health", "uniq", "uniq_slug", "register", "login",
    "create_workspace", "create_channel", "join_channel", "post_message",
    "Reporter", "ensure_cluster", "parse_rule_spec", "expand_rules", "nonjson_responses", "port_pids",
    "ws_url", "ws_connect", "ws_send_json", "ws_recv_json", "ws_wait_for", "ws_drain", "ws_close",
    "ws_closed_or_rejected", "ws_error",
]

T0 = time.monotonic()
PORT_BASE = int(os.environ.get("CHECK_PORT_BASE") or 8000)
PORTS = [PORT_BASE + i for i in range(3)]
NODES = [f"http://127.0.0.1:{p}" for p in PORTS]
APP_DIR = os.environ.get("APP_DIR") or "/app"
DEADLINE = float(os.environ.get("CHECK_DEADLINE") or 25)
MARKER = os.environ.get("CHECK_MARKER") or "/tmp/spec_cluster_started"
START_LOG = os.environ.get("CHECK_START_LOG") or "/tmp/start.log"
PASSWORD = "chk-pass-12345"
PASSWORDS = {}
MAXLINE = 200
_LIBFILE = os.path.abspath(__file__)
_HERE = os.path.dirname(_LIBFILE)


class CheckError(Exception):
    """A setup step failed; the message is already a one-line FAIL detail."""


def _one_line(s, limit=MAXLINE):
    s = re.sub(r"\s+", " ", str(s)).strip()
    return s if len(s) <= limit else s[: limit - 3] + "..."


# ---------------------------------------------------------------- HTTP

class Resp:
    """HTTP result. status is 0 when nothing answered (refused, reset, timeout)."""
    __slots__ = ("status", "json", "text", "raw", "headers", "method", "path", "node")

    def __init__(self, status, js, text, raw, headers, method, path, node):
        self.status, self.json, self.text, self.raw = status, js, text, raw
        self.headers, self.method, self.path, self.node = headers, method, path, node

    @property
    def where(self):
        """'PATCH /api/x (node1)' for FAIL details."""
        return f"{self.method} {self.path}" + (f" (node{self.node})" if self.node else "")

    @property
    def ctype(self):
        return self.headers.get("content-type", "")

    def get(self, *keys, default=None):
        """Safe nested lookup: r.get("workspace", "slug"); ints index lists."""
        cur = self.json
        for k in keys:
            try:
                cur = cur[k]
            except (KeyError, IndexError, TypeError):
                return default
        return cur

    def __repr__(self):
        return f"<{self.status} {self.where} {self.text[:80]!r}>"


_NONJSON = []


def _why(e, timeout):
    """Short reason for a request that got no HTTP answer (shown after 'no answer (' in FAIL details)."""
    if isinstance(e, TimeoutError):
        return f"timeout after {timeout}s"
    if isinstance(e, ConnectionRefusedError):
        return "connection refused"
    if isinstance(e, http.client.RemoteDisconnected):
        return "closed with no response: handler crashed?"
    if isinstance(e, ConnectionResetError):
        return "connection reset"
    if getattr(e, "errno", None) in (49, 99):  # EADDRNOTAVAIL (mac / linux): client ran out of local ports
        return "EADDRNOTAVAIL: client out of local ports"
    if isinstance(e, (ValueError, http.client.InvalidURL)):  # non-ASCII path / token, newline in a header
        return _one_line(f"request not sent: {type(e).__name__}: {e}", 90)
    return _one_line(f"{type(e).__name__}: {e}", 90)


def call(method, path, body=None, token=None, node=0, timeout=5, raw_body=None, headers=None):
    """One HTTP request to node 0/1/2. body -> JSON; raw_body -> sent as-is (both get Content-Type
    application/json). token -> 'Authorization: Bearer <token>'. headers override/add (value None removes)."""
    h, data = {}, None
    if raw_body is not None:
        data = raw_body.encode() if isinstance(raw_body, str) else raw_body
        h["Content-Type"] = "application/json"
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    if token is not None:
        h["Authorization"] = f"Bearer {token}"
    for k, v in (headers or {}).items():
        if v is None:
            h.pop(k, None)
        else:
            h[k] = v
    conn = http.client.HTTPConnection("127.0.0.1", PORT_BASE + node, timeout=timeout)
    try:
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read()
        status, hdrs = r.status, {k.lower(): v for k, v in r.getheaders()}
    except Exception as e:  # noqa: BLE001  never raises: any failure is status 0 with the reason in .text
        return Resp(0, None, f"no answer ({_why(e, timeout)})"[:300], b"", {}, method, path, node)
    finally:
        conn.close()
    text = raw.decode("utf-8", "replace")
    try:
        js = json.loads(text) if text.strip() else None
    except ValueError:
        js = None
    if path.startswith("/api") and not (isinstance(js, dict) and hdrs.get("content-type", "").startswith("application/json")):
        _NONJSON.append(_one_line(f"{method} {path} -> {status} {hdrs.get('content-type') or 'no content-type'} {text[:40]!r}"))
        del _NONJSON[:-20]
    return Resp(status, js, text[:300], raw, hdrs, method, path, node)


def nonjson_responses():
    """Last <=20 /api responses whose body was not a JSON object or whose Content-Type was not application/json."""
    return list(_NONJSON)


def health(node, timeout=2):
    return call("GET", "/api/health", node=node, timeout=timeout)


# ---------------------------------------------------------------- unique names and setup

_PROC = secrets.token_hex(3)          # 6 hex chars per process
_CTR = itertools.count(1)


def uniq(prefix="chk"):
    """Unique lowercase username-safe id: letters/digits/underscore, e.g. 'own_3fa9c21'."""
    p = re.sub(r"[^a-z0-9_]+", "_", str(prefix).lower()).strip("_")[:12] or "u"
    return f"{p}_{_PROC}{next(_CTR)}"


def uniq_slug(prefix="chk"):
    """Unique kebab-case slug / channel name (^[a-z0-9-]{2,32}$), e.g. 'ws-3fa9c22'."""
    p = re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]+", "-", str(prefix).lower())).strip("-") or "c"
    tail = f"{_PROC}{next(_CTR)}"
    return f"{p[: 31 - len(tail)].rstrip('-') or 'c'}-{tail}"


def _setup_fail(what, r, expected):
    return CheckError(_one_line(f"setup: {what} expected {expected}, got {r.status} ({r.where}) {r.text[:80]}"))


def register(prefix="u", node=0, password=PASSWORD):
    """POST /api/auth/register with a fresh username -> (token, user). Raises CheckError unless 201 {user, token}."""
    name = uniq(prefix)
    r = call("POST", "/api/auth/register", {"username": name, "password": password, "display_name": f"Chk {name}"}, node=node)
    tok, user = r.get("token"), r.get("user")
    if r.status != 201 or not isinstance(tok, str) or not isinstance(user, dict):
        raise _setup_fail(f"register {name}", r, "201 {user, token}")
    PASSWORDS[name] = password
    return tok, user


def login(username, password=None, node=0):
    """POST /api/auth/login -> (token, user). password defaults to the one register() used. Raises CheckError unless 200."""
    pw = password if password is not None else PASSWORDS.get(username, PASSWORD)
    r = call("POST", "/api/auth/login", {"username": username, "password": pw}, node=node)
    tok, user = r.get("token"), r.get("user")
    if r.status != 200 or not isinstance(tok, str) or not isinstance(user, dict):
        raise _setup_fail(f"login {username}", r, "200 {user, token}")
    return tok, user


def create_workspace(token, prefix="ws", node=0):
    """POST /api/workspaces {slug, name} -> (workspace, general_channel). Raises CheckError unless 201."""
    slug = uniq_slug(prefix)
    r = call("POST", "/api/workspaces", {"slug": slug, "name": f"Chk {slug}"}, token=token, node=node)
    ws, gen = r.get("workspace"), r.get("general_channel")
    if r.status != 201 or not isinstance(ws, dict) or not isinstance(gen, dict):
        raise _setup_fail(f"create workspace {slug}", r, "201 {workspace, general_channel}")
    return ws, gen


def create_channel(token, slug, prefix="ch", is_private=False, topic=None, node=0):
    """POST /api/workspaces/{slug}/channels -> channel dict. Raises CheckError unless 201 {channel}."""
    body = {"name": uniq_slug(prefix), "is_private": is_private}
    if topic is not None:
        body["topic"] = topic
    r = call("POST", f"/api/workspaces/{slug}/channels", body, token=token, node=node)
    ch = r.get("channel")
    if r.status != 201 or not isinstance(ch, dict):
        raise _setup_fail(f"create channel {body['name']}", r, "201 {channel}")
    return ch


def join_channel(token, channel_id, node=0):
    """POST /api/channels/{id}/join -> channel dict. Raises CheckError unless 200 {channel}."""
    r = call("POST", f"/api/channels/{channel_id}/join", token=token, node=node)
    if r.status != 200 or not isinstance(r.get("channel"), dict):
        raise _setup_fail(f"join channel {channel_id}", r, "200 {channel}")
    return r.get("channel")


def post_message(token, channel_id, body="hello", parent_id=None, node=0):
    """POST /api/channels/{id}/messages -> message dict. Raises CheckError unless 201 {message}."""
    b = {"body": body}
    if parent_id is not None:
        b["parent_id"] = parent_id
    r = call("POST", f"/api/channels/{channel_id}/messages", b, token=token, node=node)
    if r.status != 201 or not isinstance(r.get("message"), dict):
        raise _setup_fail(f"post in channel {channel_id}", r, "201 {message}")
    return r.get("message")


def port_pids(port):
    """PIDs listening on a TCP port (ss -ltnp on Linux, lsof elsewhere). Never matches by process name."""
    try:
        if sys.platform.startswith("linux"):
            out = subprocess.run(["ss", "-Hltnp"], capture_output=True, text=True, timeout=3).stdout
            pids = set()
            for line in out.splitlines():
                f = line.split()
                if len(f) >= 4 and f[3].endswith(f":{port}"):
                    pids.update(int(x) for x in re.findall(r"pid=(\d+)", line))
            return sorted(pids)
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True, timeout=3).stdout
        return sorted({int(x) for x in out.split() if x.isdigit()})
    except (OSError, subprocess.SubprocessError):
        return []


# ---------------------------------------------------------------- rule ids

_ID = re.compile(r"^(.*?)(\d+)$")


def _split_id(rid):
    m = _ID.match(rid)
    return (m.group(1), int(m.group(2))) if m else (rid, None)


def _ranges_in(tok, allow_short):
    """All (prefix, lo, hi) readings of a token like 'A5-A9', 'M0-1-M0-4' or (allow_short) 'A5-9'."""
    out = []
    for k, ch in enumerate(tok):
        if ch != "-":
            continue
        (lp, a), right = _split_id(tok[:k]), tok[k + 1:]
        if a is None or not lp:
            continue
        if right.isdigit():
            if allow_short:
                out.append((lp, a, int(right)))
            continue
        rp, b = _split_id(right)
        if b is not None and rp == lp:
            out.append((lp, a, b))
    return out


def parse_rule_spec(spec):
    """'A1,A3,A5-A9,R*' -> predicate(rule_id) -> bool, or None meaning 'all rules'.
    Forms: exact id, PREFIX* glob, ranges 'A5-A9' / 'A5-9' / 'M0-1-M0-4'. Unknown ids just match nothing."""
    toks = [t.strip().upper() for t in re.split(r"[,\s]+", spec or "") if t.strip()]
    if not toks or any(t in ("*", "ALL") for t in toks):
        return None
    exact, prefixes, ranges = set(), [], []
    for t in toks:
        if t.endswith("*"):
            prefixes.append(t[:-1])
            continue
        exact.add(t)
        ranges.extend(_ranges_in(t, allow_short=True))

    def sel(rid):
        r = str(rid).upper()
        if r in exact or any(r.startswith(p) for p in prefixes):
            return True
        p, n = _split_id(r)
        return n is not None and any(p == lp and a <= n <= b for lp, a, b in ranges)
    return sel


def expand_rules(rules):
    """Rule universe -> ordered [(id, desc)]. Accepts None, 'R1-R11,M0-1-M0-4,A1-A40' (full ids on both
    sides of a range), a list of ids, a list of (id, desc) pairs, or a dict {id: desc}."""
    if not rules:
        return []
    if isinstance(rules, dict):
        return [(str(k), str(v or "")) for k, v in rules.items()]
    items = re.split(r"[,\s]+", rules) if isinstance(rules, str) else list(rules)
    out, seen = [], set()
    for it in items:
        if not it:
            continue
        rid, desc = (it[0], it[1]) if isinstance(it, (tuple, list)) else (str(it).strip(), "")
        ids = [rid]
        if isinstance(it, str):
            rg = _ranges_in(rid, allow_short=False)
            if rg:
                lp, a, b = rg[0]
                ids = [f"{lp}{n}" for n in range(a, b + 1)]
        for i in ids:
            if i not in seen:
                seen.add(i)
                out.append((i, desc))
    return out


def _compress(ids):
    """['A1','A2','A3','B7'] -> 'A1-A3,B7' (consecutive numbers with the same prefix)."""
    out, run = [], []
    for rid in ids:
        p, n = _split_id(rid)
        if run and n is not None and run[-1][0] == p and run[-1][1] is not None and n == run[-1][1] + 1:
            run.append((p, n, rid))
            continue
        if run:
            out.append(run[0][2] if len(run) == 1 else f"{run[0][2]}-{run[-1][2]}")
        run = [(p, n, rid)]
    if run:
        out.append(run[0][2] if len(run) == 1 else f"{run[0][2]}-{run[-1][2]}")
    return ",".join(out)


def _where(tb):
    frames = traceback.extract_tb(tb) if tb else []
    mine = [f for f in frames if os.path.abspath(f.filename) != _LIBFILE]
    f = (mine or frames)[-1] if frames else None
    return f"{os.path.basename(f.filename)}:{f.lineno}" if f else "?"


# ---------------------------------------------------------------- reporter

class Reporter:
    """Collects one status per rule id (any FAIL wins over PASS) and prints <=200-char lines:
        FAIL A12 admin cannot demote another admin: expected 403, got 200 (PATCH /api/workspaces/x/members/7)
    Default output: FAIL/SKIP lines + RESULT. -v / CHECK_VERBOSE=1: PASS lines too.
    `rules` (optional) is the universe this script reports on; selected rules that never got a result are
    reported as SKIP at finish (reason: 'deadline', 'not run: script crashed in X', or 'no result')."""

    def __init__(self, component_name, rules=None, argv=None):
        self.name = component_name
        args = sys.argv[1:] if argv is None else list(argv)
        self.verbose = os.environ.get("CHECK_VERBOSE", "") not in ("", "0")
        spec = os.environ.get("CHECK_RULES", "")
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-v", "--verbose"):
                self.verbose = True
            elif a == "--rules" and i + 1 < len(args):
                spec, i = args[i + 1], i + 1
            elif a.startswith("--rules="):
                spec = a.split("=", 1)[1]
            i += 1
        self.spec = spec.strip()
        self._sel = parse_rule_spec(self.spec)
        self.universe = expand_rules(rules)
        self.desc = {rid: d for rid, d in self.universe}
        self.status = {}
        self.cur = None
        self._lock = threading.RLock()
        self._done = False
        self._deadline_skips = []
        # quiet mode bounds the output: at most max_fail_lines FAIL lines (the rest are counted and named in one
        # HINT line), a detail already printed for another rule becomes "same failure as <rid>", and the rules
        # that never ran are grouped into one SKIP line per reason.
        self.max_fail_lines = int(os.environ.get("CHECK_MAX_FAIL_LINES") or 25)
        self._fail_lines, self._hidden_fails, self._first_detail = 0, [], {}
        sys.excepthook = self._excepthook
        threading.excepthook = self._thread_excepthook
        if self.verbose:
            self._print(f"CHECK {self.name}: rules {self.spec or 'all'}, nodes :{PORTS[0]}-{PORTS[2]}, deadline {DEADLINE:g}s")
        if self.universe and self._sel is not None and not any(self._sel(r) for r, _ in self.universe):
            self._emit("SKIP", "RULES", f"--rules '{self.spec}' matched no rule of {self.name}", "nothing tested", force=True)
        t = threading.Timer(max(0.0, DEADLINE - self.elapsed()), self._on_deadline)
        t.daemon = True
        t.start()

    # -- selection and timing
    def elapsed(self):
        return time.monotonic() - T0

    def remaining(self):
        return DEADLINE - self.elapsed()

    def selected(self, rid):
        return self._sel is None or self._sel(rid)

    def want(self, rid):
        """True if rid is selected (--rules). Also the cooperative deadline check; marks rid as the current rule."""
        if self.elapsed() > DEADLINE:
            self._on_deadline()
        if not self.selected(rid):
            return False
        self.cur = rid
        return True

    # -- results
    def ok(self, rid, desc):
        self._emit("PASS", rid, desc, "")

    def fail(self, rid, desc, detail=""):
        self._emit("FAIL", rid, desc, detail)

    def check(self, rid, desc, cond, detail=""):
        """Record PASS if cond else FAIL with detail. Returns bool(cond)."""
        self._emit("PASS" if cond else "FAIL", rid, desc, "" if cond else detail)
        return bool(cond)

    def skip(self, rid, desc, why):
        self._emit("SKIP", rid, desc, why)

    def expect(self, rid, desc, r, status, keys=None, has=None):
        """Assert r.status (int or tuple of ints); then optionally the top-level JSON keys:
        keys = exact set, has = required subset. FAIL detail names expected/actual and the request."""
        exp = tuple(status) if isinstance(status, (list, tuple, set)) else (status,)
        es = "/".join(str(s) for s in exp)
        if r.status not in exp:
            got = r.text if r.status == 0 else f"{r.status} {r.text[:60]}"
            return self.check(rid, desc, False, f"expected {es}, got {got} ({r.where})")
        if keys is not None or has is not None:
            got = sorted(r.json) if isinstance(r.json, dict) else None
            if got is None:
                return self.check(rid, desc, False, f"expected a JSON object, got {r.text[:60]!r} ({r.where})")
            if keys is not None and set(got) != set(keys):
                return self.check(rid, desc, False, f"keys {got} != {sorted(keys)} ({r.where})")
            if has is not None and not set(has) <= set(got):
                return self.check(rid, desc, False, f"missing keys {sorted(set(has) - set(got))} ({r.where})")
        return self.check(rid, desc, True)

    def run(self, rid, desc, fn, *a, **kw):
        """Run fn if rid is selected; a CheckError or any exception becomes FAIL rid (the script continues)."""
        if not self.want(rid):
            return None
        try:
            return fn(*a, **kw)
        except CheckError as e:
            self.fail(rid, desc, str(e))
        except Exception as e:  # noqa: BLE001
            self.fail(rid, desc, f"crashed: {type(e).__name__}: {e} ({_where(e.__traceback__)})")
        return None

    def rule(self, rid, desc):
        """Decorator form of run(): the function runs immediately (if selected)."""
        def deco(fn):
            self.run(rid, desc, fn)
            return fn
        return deco

    def finish(self):
        """Print RESULT and exit: 0 iff 0 failed and 0 skipped."""
        with self._lock:
            if self._done:
                return
            self._close("no result (the check never tested it)")
        sys.exit(self._code())

    # -- internals
    def _print(self, line):
        try:
            print(_one_line(line), flush=True)
        except (BrokenPipeError, ValueError):  # stdout closed early (piped into head): stop without a traceback
            _quiet_exit(1)

    def _emit(self, kind, rid, desc, detail, force=False):
        rid = str(rid)
        if not force and not self.selected(rid):
            return
        with self._lock:
            if self._done:
                return
            self.cur = rid if not force else self.cur
            old = self.status.get(rid)
            if kind == "FAIL" or old is None or (old == "skip" and kind == "PASS"):
                self.status[rid] = {"PASS": "pass", "FAIL": "fail", "SKIP": "skip"}[kind]
            if kind == "PASS" and not self.verbose:
                return
            detail = str(detail or "")
            if kind == "FAIL" and not self.verbose:
                if not force and self._fail_lines >= self.max_fail_lines:
                    if rid not in self._hidden_fails:
                        self._hidden_fails.append(rid)
                    return
                self._fail_lines += 1
                first = self._first_detail.setdefault(detail, rid) if len(detail) >= 40 else rid
                if first != rid:
                    detail = f"same failure as {first}"
            d = _one_line(desc, 90 if detail else 190)  # keep room for the detail (expected/actual)
            self._print(f"{kind} {rid}{' ' + d if d else ''}{': ' + _one_line(detail, 400) if detail else ''}")

    def _close(self, why_unreported):
        """Under the lock: SKIP the selected universe rules with no result, then print RESULT."""
        if why_unreported:
            pend = [(rid, d) for rid, d in self.universe if self.selected(rid) and rid not in self.status]
            if self.verbose or len(pend) <= 2:
                for rid, d in pend:
                    self._emit("SKIP", rid, d, why_unreported, force=True)
            else:  # one line for all of them
                for rid, _ in pend:
                    self.status[rid] = "skip"
                ids = _compress([rid for rid, _ in pend])
                self._print(f"SKIP {ids if len(ids) <= 110 else ids[:107] + '...'} ({len(pend)} rules): {why_unreported}")
            if why_unreported.startswith("deadline"):
                self._deadline_skips.extend(rid for rid, _ in pend)
        if self._hidden_fails:
            ids = [r for r in self._hidden_fails if self.status.get(r) == "fail"]
            self._print(f"HINT {len(ids)} more failing rules not shown (quiet mode caps the FAIL lines); "
                        f"see them with: --rules {_compress(ids)}")
        if self._deadline_skips:
            self._print(f"HINT rerun the skipped rules with: --rules {_compress(self._deadline_skips)}")
        v = list(self.status.values())
        self._print(f"RESULT: {v.count('pass')} passed, {v.count('fail')} failed, {v.count('skip')} skipped in {self.elapsed():.1f}s")
        self._done = True
        path = os.environ.get("CHECK_STATUS_FILE")
        if path:  # run_checks.py merges the per-rule results of several checks
            try:
                with open(path, "w") as fh:
                    json.dump(self.status, fh)
            except OSError:
                pass

    def _code(self):
        v = list(self.status.values())
        return 0 if v.count("fail") == 0 and v.count("skip") == 0 else 1

    def _on_deadline(self):
        with self._lock:
            if self._done:
                return
            if not self.universe:
                self._emit("SKIP", "*", "remaining rules", f"deadline {DEADLINE:g}s reached", force=True)
            self._close(f"deadline {DEADLINE:g}s reached")
            code = self._code()
        _flush()
        os._exit(code)

    def _excepthook(self, et, ev, tb):
        if issubclass(et, KeyboardInterrupt):
            return sys.__excepthook__(et, ev, tb)
        if issubclass(et, BrokenPipeError):  # a check's own print() hit a closed stdout
            _quiet_exit(1)
        with self._lock:
            if not self._done:
                rid = self.cur or "SETUP"
                msg = str(ev) if issubclass(et, CheckError) else f"crashed: {et.__name__}: {ev} ({_where(tb)})"
                self._emit("FAIL", rid, self.desc.get(rid, "before the first rule" if rid == "SETUP" else ""), msg, force=True)
                self._close(f"not run: script stopped in {rid}")
            code = self._code()
        _flush()
        os._exit(code)

    def _thread_excepthook(self, args):
        """An exception in a helper thread (writer, pool worker): one FAIL line for the current rule, no traceback."""
        if args.exc_type is SystemExit:
            return
        if issubclass(args.exc_type, BrokenPipeError):
            _quiet_exit(1)
        with self._lock:
            if self._done:
                return
            rid = self.cur or "SETUP"
            self._emit("FAIL", rid, self.desc.get(rid, ""), f"check crashed in a thread: {args.exc_type.__name__}: "
                       f"{args.exc_value} ({_where(args.exc_traceback)})", force=True)


def _flush():
    try:
        sys.stdout.flush()
    except (BrokenPipeError, ValueError):
        _quiet_exit(1)


def _quiet_exit(code=1):
    """stdout is gone (the reader, e.g. head, exited): point fds 1/2 at /dev/null so nothing prints a traceback, then exit."""
    try:
        fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
    except OSError:
        pass
    os._exit(code)


# ---------------------------------------------------------------- cluster

def _down_nodes(timeout=2):
    res = [None, None, None]

    def probe(i):
        res[i] = health(i, timeout)
    ths = [threading.Thread(target=probe, args=(i,), daemon=True) for i in range(3)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout + 1)
    return [i for i in range(3) if not (res[i] is not None and res[i].status == 200)]


def _stale_file():
    """First *.py / *.sql / start.sh under APP_DIR (depth <= 2) newer than MARKER (any, if MARKER is missing)."""
    try:
        mark = os.path.getmtime(MARKER)
    except OSError:
        mark = None
    skip = {"data", "venv", ".venv", "env", "node_modules", ".git", "__pycache__", "site-packages", "static"}
    base_depth = APP_DIR.rstrip("/").count("/")
    for root, dirs, files in os.walk(APP_DIR):
        dirs[:] = [] if root.rstrip("/").count("/") - base_depth >= 2 else [d for d in dirs if d not in skip]
        for fn in files:
            if fn.endswith((".py", ".sql")) or fn == "start.sh":
                p = os.path.join(root, fn)
                try:
                    if mark is None or os.path.getmtime(p) > mark:
                        return p
                except OSError:
                    pass
    return None


def _run_restart(timeout=20):
    """Run common/restart.sh (killed after `timeout` s) and print its output (<= 12 lines)."""
    script = os.path.join(_HERE, "restart.sh")
    try:
        p = subprocess.Popen(["bash", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    except OSError as e:
        print(_one_line(f"restart.sh could not run: {e}"), flush=True)
        return
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            out, _ = p.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            out = b""
        out += f"\nrestart.sh did not finish within {timeout:.0f}s".encode()
    for line in out.decode("utf-8", "replace").splitlines()[:14]:
        if line.strip():
            print(_one_line(line), flush=True)


def ensure_cluster(rep):
    """Health on the 3 nodes. Unless CHECK_NO_RESTART is set (or not on Linux): if a node is down or a
    *.py/*.sql/start.sh under APP_DIR is newer than the marker, run common/restart.sh (<=20 s, less when the
    deadline is near) and re-check.
    Still down -> 'FAIL M0 cluster not answering /api/health on <ports> (see /tmp/start.log)', RESULT, exit 1."""
    down = _down_nodes()
    can_restart = not os.environ.get("CHECK_NO_RESTART") and (
        sys.platform.startswith("linux") or os.environ.get("CHECK_RESTART_ANY_OS"))
    if can_restart and (down or _stale_file()):
        _run_restart(timeout=max(3.0, min(20.0, DEADLINE - (time.monotonic() - T0) - 4)))  # 4 s: re-probe + report
        down = _down_nodes()
    if down:
        ports = ",".join(str(PORT_BASE + i) for i in down)
        with rep._lock:
            rep._emit("FAIL", "M0", f"cluster not answering /api/health on {ports} (see {START_LOG} and /tmp/huddle-node<n>.log)", "", force=True)
            rep._close(None)
        sys.exit(1)
    return True


# ---------------------------------------------------------------- WebSocket (websockets 13.1 sync client)

_WS_ERR = [""]


def ws_error():
    """Why the last WS helper returned None/False (empty when it succeeded)."""
    return _WS_ERR[0]


def _set_err(msg):
    _WS_ERR[0] = _one_line(msg, 180)


def _wsmod():
    try:
        from websockets.sync.client import connect
        import websockets.exceptions as wx
        return connect, wx
    except Exception as e:  # noqa: BLE001
        _set_err(f"websockets not importable ({type(e).__name__}); run checks with /opt/test-venv/bin/python")
        return None, None


def ws_url(node, token):
    q = "" if token is None else f"?token={quote(str(token), safe='')}"
    return f"ws://127.0.0.1:{PORT_BASE + node}/api/ws{q}"


def ws_connect(node, token, timeout=3):
    """Open ws://127.0.0.1:<port>/api/ws?token=... -> connection, or None (reason in ws_error())."""
    connect, wx = _wsmod()
    if connect is None:
        return None
    try:
        ws = connect(ws_url(node, token), open_timeout=timeout, close_timeout=1, max_size=None)
    except wx.InvalidStatus as e:
        _set_err(f"handshake rejected: HTTP {e.response.status_code} (GET /api/ws on node{node})")
        return None
    except TimeoutError:
        _set_err(f"no handshake answer within {timeout}s (GET /api/ws on node{node})")
        return None
    except Exception as e:  # noqa: BLE001
        _set_err(f"connect failed: {type(e).__name__}: {e} (GET /api/ws on node{node})")
        return None
    _set_err("")
    return ws


def ws_send_json(ws, obj):
    """Send one JSON text frame. Returns True, or False (reason in ws_error())."""
    try:
        ws.send(json.dumps(obj))
        return True
    except Exception as e:  # noqa: BLE001
        _set_err(f"send failed: {type(e).__name__}: {e}")
        return False


def _recv(ws, timeout):
    """-> ('frame', obj) | ('badjson', text) | ('timeout', None) | ('closed', reason) | ('error', reason)"""
    try:
        msg = ws.recv(timeout=max(0.01, timeout))
    except TimeoutError:
        return "timeout", None
    except Exception as e:  # noqa: BLE001
        if type(e).__name__.startswith("ConnectionClosed"):
            rc = getattr(e, "rcvd", None)
            return "closed", f"connection closed (code {getattr(rc, 'code', None)} {getattr(rc, 'reason', '')!r})"
        return "error", f"{type(e).__name__}: {e}"
    if isinstance(msg, bytes):
        msg = msg.decode("utf-8", "replace")
    try:
        return "frame", json.loads(msg)
    except ValueError:
        return "badjson", msg[:120]


def ws_recv_json(ws, timeout=3):
    """Next frame parsed as JSON, or None on timeout / close / non-JSON frame (reason in ws_error())."""
    kind, val = _recv(ws, timeout)
    if kind == "frame":
        _set_err("")
        return val
    _set_err({"timeout": f"no frame within {timeout}s", "badjson": f"non-JSON frame {val!r}"}.get(kind, val))
    return None


def _ftype(f):
    return f.get("type") if isinstance(f, dict) else type(f).__name__


def ws_wait_for(ws, predicate, timeout=3, seen=None):
    """Read frames until predicate(frame) is true -> that frame; None after timeout/close (ws_error() lists
    the frame types skipped). predicate may be a string: matches frame['type']. Non-matching frames are
    appended to `seen` if a list is given."""
    if isinstance(predicate, str):
        want = predicate
        predicate = lambda f: isinstance(f, dict) and f.get("type") == want  # noqa: E731
    end, skipped = time.monotonic() + timeout, []
    while True:
        left = end - time.monotonic()
        if left <= 0:
            _set_err(f"no matching frame within {timeout}s; got types {skipped[:12]}")
            return None
        kind, val = _recv(ws, left)
        if kind == "frame":
            try:
                hit = predicate(val)
            except Exception:  # noqa: BLE001
                hit = False
            if hit:
                _set_err("")
                return val
            skipped.append(_ftype(val))
            if seen is not None:
                seen.append(val)
        elif kind == "badjson":
            skipped.append("non-JSON")
        elif kind == "timeout":
            continue
        else:
            _set_err(f"{val}; got types {skipped[:12]}")
            return None


def ws_drain(ws, quiet=0.5, max_time=3):
    """All frames that arrive until none comes for `quiet` seconds (bounded by max_time)."""
    out, end = [], time.monotonic() + max_time
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return out
        kind, val = _recv(ws, min(quiet, left))
        if kind == "frame":
            out.append(val)
        elif kind == "badjson":
            out.append({"_non_json": val})
        else:
            return out


def ws_close(ws):
    try:
        if ws is not None:
            ws.close()
    except Exception:  # noqa: BLE001
        pass


def _raw_ws_status(node, token, timeout):
    """Stdlib fallback: send the Upgrade request, return (status_code or None, sock or None, reason)."""
    port = PORT_BASE + node
    path = "/api/ws" + ("" if token is None else f"?token={quote(str(token), safe='')}")
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        s.settimeout(timeout)
        s.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n" not in buf:
            chunk = s.recv(1024)
            if not chunk:
                s.close()
                return None, None, "connection dropped before a status line"
            buf += chunk
        m = re.match(rb"HTTP/1\.[01] (\d{3})", buf)
        return (int(m.group(1)) if m else None), s, buf.split(b"\r\n", 1)[0].decode("latin-1")
    except TimeoutError:
        return None, None, "timeout"
    except OSError as e:
        return None, None, f"{type(e).__name__}: {e}"


def ws_closed_or_rejected(node, bad_token, timeout=3, strict=False):
    """True if a WS handshake with bad_token (None = no ?token=) is refused (non-101 status or the connection
    is dropped during the handshake), or - unless strict - accepted and then closed by the server within 1 s.
    False on 101-and-stays-open, on timeout, or when nothing listens. Reason in ws_error().
    M0-3 should use strict=True (the contract wants a refusal before the upgrade)."""
    connect, wx = _wsmod()
    if connect is None:
        code, s, why = _raw_ws_status(node, bad_token, timeout)
        if code is None:
            _set_err(f"no status line ({why}) on node{node}")
            return why.startswith("connection dropped")
        if code != 101:
            s.close()
            _set_err(f"handshake rejected: HTTP {code}")
            return True
        if strict:
            s.close()
            _set_err("accepted with 101 (must be refused before the upgrade)")
            return False
        try:
            s.settimeout(1.0)
            b = s.recv(2)
            closed = (not b) or (b[0] & 0x0F) == 0x8
        except OSError:
            closed = False
        s.close()
        _set_err("accepted (101) then closed" if closed else "accepted (101) and stayed open")
        return closed
    try:
        ws = connect(ws_url(node, bad_token), open_timeout=timeout, close_timeout=1)
    except wx.InvalidStatus as e:
        _set_err(f"handshake rejected: HTTP {e.response.status_code}")
        return True
    except TimeoutError:
        _set_err(f"no handshake answer within {timeout}s on node{node}")
        return False
    except ConnectionRefusedError:
        _set_err(f"connection refused on node{node} (node down?)")
        return False
    except (wx.InvalidHandshake, EOFError, ConnectionError) as e:
        _set_err(f"connection dropped during the handshake ({type(e).__name__})")
        return True
    except Exception as e:  # noqa: BLE001
        _set_err(f"connect error: {type(e).__name__}: {e}")
        return False
    if strict:
        ws_close(ws)
        _set_err("accepted with 101 (must be refused before the upgrade)")
        return False
    end = time.monotonic() + 1.0
    while True:
        kind, _ = _recv(ws, end - time.monotonic())
        if kind in ("closed", "error"):
            _set_err("accepted (101) then closed")
            return True
        if kind == "timeout" or time.monotonic() >= end:
            ws_close(ws)
            _set_err("accepted (101) and stayed open")
            return False

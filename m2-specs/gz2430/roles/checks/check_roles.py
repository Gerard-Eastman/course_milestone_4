#!/usr/bin/env python3
"""Component A check: auth, workspaces, joining, roles, invitations, join_mode (A1-A40), the shared REST rules
R1-R11 as they apply to A endpoints, and the boot conditions M0-1..M0-4.

usage:  bash check_roles.sh [-v] [--rules "A1,A3,A5-A9,R*"]
env:    CHECK_PORT_BASE (8000)  CHECK_NO_RESTART=1  CHECK_VERBOSE=1  CHECK_DEADLINE (25 s)
        CHECK_KILL_TEST    M0-4 kill -9s the owner of port BASE+1 and waits <= 10 s for it to come back (default ON;
                           CHECK_KILL_TEST=0 only checks health). M0-4 runs last, after every other rule.
        APP_DIR (/app)     the file-level parts of M0-1 (start.sh syntax, imports) and R9 (i) run only if it exists
        CHECK_SCOPE        staged checks: rule ids whose endpoints exist so far (e.g. "M0-1-M0-4,R1-R11,A1-A5");
                           assertions that need an endpoint of a rule outside it are not run. Unset = all endpoints.
Also reports B2, B4, B5, B12, B13, B14 (only when selected): assertions of A blocks that call those B endpoints
(channel name/duplicate in the create order, workspace detail, channel members, archive, join on an archived channel).
Output: only FAIL/SKIP lines (one per rule, <= 200 chars) + "RESULT: ..."; -v also prints PASS lines.
Every rule prints ONE line; "[1 of N]" means N assertions failed and the first one is shown.
Written from instruction.md and the spec rules only.
"""
import ast
import glob
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

_D = os.path.dirname(os.path.abspath(__file__))  # common/ is ../common, or ../../common when packaged as /spec/<c>/checks
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
import lib as _lib  # noqa: E402
from lib import *  # noqa: E402,F401,F403

# ---------------------------------------------------------------- every response is recorded (R1/R7/R8/R10/R11 walk them)

LOG = []
_lib_call = _lib.call


def call(method, path, body=None, token=None, node=0, timeout=5, raw_body=None, headers=None):
    r = _lib_call(method, path, body=body, token=token, node=node, timeout=timeout, raw_body=raw_body, headers=headers)
    LOG.append(r)
    return r


_lib.call = call  # lib helpers (register, health, ...) go through the recorder too

DESC = {
    "R1": "JSON object bodies + application/json everywhere",
    "R2": "Bearer auth, 401 before anything else",
    "R3": "exact success codes (201 creates, else 200)",
    "R4": "400 bad input, 404 unknown path id",
    "R5": "error precedence",
    "R6": "exact envelope keys",
    "R7": "timestamps ....mmmZ or null",
    "R8": "integer ids and references",
    "R9": "one shared state on the 3 nodes",
    "R10": "UserObj shape",
    "R11": "ChannelObj shape",
    "M0-1": "health on node0 + start.sh/requirements",
    "M0-2": "each node reports its own node_id",
    "M0-3": "WS rejects a bad token with 401/403",
    "M0-4": "node killed: others serve, it comes back",
    "A1": "register success",
    "A2": "register validation",
    "A3": "duplicate username 409",
    "A4": "login",
    "A5": "me",
    "A6": "WorkspaceObj and join_mode",
    "A7": "create workspace: owner and #general",
    "A8": "workspace slug/name validation",
    "A9": "duplicate slug 409",
    "A10": "list my workspaces",
    "A11": "workspace members list",
    "A12": "role model invariants",
    "A13": "join a public channel",
    "A14": "open-workspace auto-onboarding",
    "A15": "joining a private channel",
    "A16": "invite_only rejects non-member joins",
    "A17": "guests cannot join public channels",
    "A18": "join check order",
    "A19": "PATCH workspace name/join_mode",
    "A20": "PATCH workspace errors",
    "A21": "role change success",
    "A22": "role value validation",
    "A23": "role change forbidden cases",
    "A24": "role change 404 cases",
    "A25": "role change check order (matrix)",
    "A26": "transfer_ownership success",
    "A27": "transfer_ownership errors",
    "A28": "permissions follow the current owner",
    "A29": "channel creation by role",
    "A30": "channel create check order",
    "A31": "create invitation",
    "A32": "targeted invitations single-use",
    "A33": "create invitation validation",
    "A34": "create invitation permission/order",
    "A35": "list active invitations",
    "A36": "accept an invitation",
    "A37": "accept 404/403 cases and order",
    "A38": "accept by an existing member",
    "A39": "revoke an invitation",
    "A40": "invite_only: redeem, then join",
    # B rules: assertions of A blocks that need a B endpoint (detail, channel members, archive, name checks).
    # They run and are reported only when the B id is selected (component B checks pass them explicitly).
    "B2": "channel name validation (in the create order)",
    "B4": "duplicate channel name 409 (in the create order)",
    "B5": "workspace detail shows the workspace and #general",
    "B12": "channel members after create/join/accept",
    "B13": "archive/unarchive by the current owner only",
    "B14": "archived channel: join -> 423 before every other check",
}

rep = Reporter("roles", rules=DESC)

# CHECK_SCOPE (staged checks): the rule ids whose endpoints the app is expected to have built so far, e.g.
# "M0-1-M0-4,R1-R11,A1-A5". Assertions that need an endpoint outside the scope are not run. Unset = every endpoint.
_SCOPE = parse_rule_spec(os.environ.get("CHECK_SCOPE", ""))


def avail(*rids):
    """True if every rule in rids is in CHECK_SCOPE (its endpoint/feature exists in this stage)."""
    return _SCOPE is None or all(_SCOPE(r) for r in rids)

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
CODE_RE = re.compile(r"^[A-Za-z0-9]{8,}$")
ROLES = ("owner", "admin", "member", "guest")
UKEYS = ("id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji")
CKEYS = ("id", "workspace_id", "name", "is_private", "is_dm", "is_archived", "topic")
WKEYS = ("id", "slug", "name", "owner_id", "join_mode")
IKEYS = ("code", "workspace_id", "max_uses", "uses", "expires_at", "invited_user_id", "created_by", "created_at")
MKEYS = ("user_id", "role", "username", "display_name", "user")
BAD_UKEY = re.compile(r"pass|salt|token|email|pw_hash|^hash$", re.I)
MISSING = object()
BIG = 999999999


class PoolError(CheckError):
    """The shared users could not be registered: nothing else can run."""


# ---------------------------------------------------------------- per-rule accumulator

def _short(v, n=50):
    s = repr(v)
    return s if len(s) <= n else s[: n - 3] + "..."


class Blk:
    """Collects the failures of one rule; done() prints ONE line (PASS, or FAIL with the first failure + count).
    part(rid, fn) runs fn(child) for assertions of this block that belong to another rule rid (they call rid's
    endpoint); the child is reported under rid, and only when rid is selected and in CHECK_SCOPE."""

    def __init__(self, rid):
        self.rid, self.desc, self.errs, self.deferred = rid, DESC[rid], [], False
        self.kids, self.ran = {}, False

    def part(self, rid, fn):
        k = self.kids.get(rid)
        if k is None:
            k = self.kids[rid] = Blk(rid)
        if not (rep.selected(rid) and avail(rid)):
            return None
        k.ran = True
        try:
            return fn(k)
        except PoolError:
            raise
        except CheckError as e:
            k.err(str(e))
        except Exception as e:  # noqa: BLE001
            k.err(f"check crashed: {type(e).__name__}: {e} ({_lib._where(e.__traceback__)})")
        return None

    def err(self, msg):
        self.errs.append(msg)
        return False

    def ok(self, cond, msg):
        return True if cond else self.err(msg)

    def st(self, r, exp, what=""):
        exp = tuple(exp) if isinstance(exp, (tuple, list, set)) else (exp,)
        if r.status in exp:
            return True
        got = r.text if r.status == 0 else f"{r.status} {r.text[:50]}"
        return self.err(f"{what + ': ' if what else ''}expected {'/'.join(map(str, exp))}, got {got} ({r.where})")

    def keys(self, r, keys, what=""):
        got = sorted(r.json) if isinstance(r.json, dict) else None
        if got is not None and set(got) == set(keys):
            return True
        shown = got if got is not None else _short(r.text, 40)
        return self.err(f"{what + ': ' if what else ''}top-level keys {shown} != {sorted(keys)} ({r.where})")

    def eq(self, got, exp, what):
        if type(got) is type(exp) and got == exp:
            return True
        return self.err(f"{what}: expected {_short(exp)}, got {_short(got)}")

    def later(self, fn, due=None):
        """Run fn(self) after all blocks (not before monotonic time `due`; due=None: last, after the timed ones)."""
        self.deferred = True
        DEFER.append((due, self, fn))

    def done(self):
        for k in self.kids.values():
            if rep.selected(k.rid) and avail(k.rid):
                if not k.ran:
                    k.err(f"not tested: the {self.rid} steps before it failed: "
                          + (self.errs[0] if self.errs else "skipped"))
                k.done()
        if self.errs:
            n = len(self.errs)
            rep.fail(self.rid, self.desc, (f"[1 of {n}] " if n > 1 else "") + self.errs[0])
        else:
            rep.ok(self.rid, self.desc)


BLOCKS, DEFER = [], []
ALSO = {}  # block rid -> other rule ids its part() calls report (the block also runs when only those are selected)


def rule(rid, also=()):
    def deco(fn):
        BLOCKS.append((rid, fn))
        ALSO[rid] = tuple(also)
        return fn
    return deco


# ---------------------------------------------------------------- fixtures and helpers

class U:
    def __init__(self, tok, user):
        self.tok, self.user = tok, user
        self.id, self.name = user.get("id"), user.get("username")


class WS:
    def __init__(self, w, g):
        self.w, self.g = w, g
        self.slug, self.id, self.gen = w.get("slug"), w.get("id"), g.get("id")


_POOL, _POOL_ERR = [], []


def pool(n):
    """The first n shared users. Registered one at a time, the first 6 alternating nodes 0/1 (R8 reads their ids).
    Every block makes its own workspaces, so sharing users across blocks never shares roles or memberships."""
    if _POOL_ERR:
        raise PoolError(_POOL_ERR[0])
    while len(_POOL) < n:
        i = len(_POOL)
        try:
            t, u = register("p", node=(i % 2) if i < 6 else i % 3)
        except CheckError as e:
            _POOL_ERR.append(str(e))
            raise PoolError(str(e)) from None
        _POOL.append(U(t, u))
    return _POOL[:n]


def rq(method, path, u=None, body=None, node=0, raw=None, headers=None, timeout=5):
    tok = u.tok if isinstance(u, U) else u
    return call(method, path, body=body, token=tok, node=node, raw_body=raw, headers=headers, timeout=timeout)


def need(r, status, what, key=None):
    """Setup step: r.status must be `status` (and r.json[key] a dict/list) or CheckError (-> FAIL of the rule)."""
    if r.status != status or (key and not isinstance(r.get(key), (dict, list))):
        got = r.text if r.status == 0 else f"{r.status} {r.text[:60]}"
        raise CheckError(f"setup: {what}: expected {status}{' {' + key + '}' if key else ''}, got {got} ({r.where})")
    return r.get(key) if key else r


def mkws(u, node=0, prefix="rl", join_mode=None):
    slug = uniq_slug(prefix)
    body = {"slug": slug, "name": f"Chk {slug}"}
    if join_mode:
        body["join_mode"] = join_mode
    r = rq("POST", "/api/workspaces", u, body, node=node)
    w = need(r, 201, "create workspace", "workspace")
    g = need(r, 201, "create workspace", "general_channel")
    return WS(w, g)


def join(u, cid, node=0):
    return need(rq("POST", f"/api/channels/{cid}/join", u, node=node), 200, "join channel", "channel")


def set_role(owner, ws, target, role, node=0):
    r = rq("PATCH", f"/api/workspaces/{ws.slug}/members/{target.id}", owner, {"role": role}, node=node)
    return need(r, 200, f"set role {role}", "member")


def set_mode(owner, ws, mode, node=0):
    return need(rq("PATCH", f"/api/workspaces/{ws.slug}", owner, {"join_mode": mode}, node=node), 200,
                f"PATCH join_mode {mode}", "workspace")


def team(owner, admins=(), members=(), guests=(), node=0):
    """Open workspace of owner; the others are onboarded by joining #general, then promoted/demoted by the owner."""
    ws = mkws(owner, node=node)
    for i, u in enumerate([*admins, *members, *guests]):
        join(u, ws.gen, node=(i + 1) % 3)
    for u in admins:
        set_role(owner, ws, u, "admin")
    for u in guests:
        set_role(owner, ws, u, "guest")
    return ws


def roles(u, ws, node=0):
    """GET members -> ({user_id: role}, raw list)."""
    lst = need(rq("GET", f"/api/workspaces/{ws.slug}/members", u, node=node), 200, "GET members", "members")
    return {m.get("user_id"): m.get("role") for m in lst if isinstance(m, dict)}, lst


def mkchan(u, ws, private=False, node=0, prefix="c"):
    r = rq("POST", f"/api/workspaces/{ws.slug}/channels", u, {"name": uniq_slug(prefix), "is_private": private}, node=node)
    return need(r, 201, f"create {'private' if private else 'public'} channel", "channel").get("id")


def chm(u, cid, node=0):
    """GET /api/channels/{id}/members -> list of user ids (duplicates kept)."""
    lst = need(rq("GET", f"/api/channels/{cid}/members", u, node=node), 200, "GET channel members", "members")
    return [m.get("id") for m in lst if isinstance(m, dict)]


def my_ws(u, node=0):
    return need(rq("GET", "/api/workspaces", u, node=node), 200, "GET /api/workspaces", "workspaces")


def ws_item(u, slug, node=0):
    items = [w for w in my_ws(u, node) if isinstance(w, dict) and w.get("slug") == slug]
    return items[0] if items else None


def invite(u, ws, body=None, node=0):
    r = rq("POST", f"/api/workspaces/{ws.slug}/invitations", u, {} if body is None else body, node=node)
    return need(r, 201, f"create invitation {body or {}}", "invitation")


def inv_list(u, ws, node=0):
    lst = need(rq("GET", f"/api/workspaces/{ws.slug}/invitations", u, node=node), 200, "GET invitations", "invitations")
    return {i.get("code"): i for i in lst if isinstance(i, dict)}


def accept(u, code, node=0):
    return rq("POST", f"/api/invitations/{code}/accept", u, node=node)


def parse_ts(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def walk(o):
    """Yield (key, value) for every key of every dict nested in o."""
    if isinstance(o, dict):
        for k, v in o.items():
            yield k, v
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


def userobj_err(u):
    if not isinstance(u, dict):
        return f"not an object: {_short(u)}"
    miss = [k for k in UKEYS if k not in u]
    if miss:
        return f"missing keys {miss}"
    if type(u["id"]) is not int:
        return f"id must be an int, got {_short(u['id'])}"
    nonstr = [k for k in UKEYS[1:] if not isinstance(u[k], str)]
    if nonstr:
        return f"{nonstr} must be strings (never null), got {_short([u[k] for k in nonstr])}"
    bad = [k for k in u if BAD_UKEY.search(str(k))]
    if bad:
        return f"must not contain {bad}"
    return None


def chanobj_err(c, ws_id=None):
    if not isinstance(c, dict):
        return f"not an object: {_short(c)}"
    miss = [k for k in CKEYS if k not in c]
    if miss:
        return f"missing keys {miss}"
    if type(c["id"]) is not int or type(c["workspace_id"]) is not int:
        return f"id/workspace_id must be ints, got {_short(c['id'])}/{_short(c['workspace_id'])}"
    if not isinstance(c["name"], str) or "#" in c["name"]:
        return f"name must be a string without '#', got {_short(c['name'])}"
    nb = [k for k in ("is_private", "is_dm", "is_archived") if type(c[k]) is not bool]
    if nb:
        return f"{nb} must be JSON booleans, got {_short([c[k] for k in nb])}"
    if c["is_dm"] is not False:
        return "is_dm must be false (not a DM)"
    if not isinstance(c["topic"], str):
        return f"topic must be a string (never null), got {_short(c['topic'])}"
    if ws_id is not None and c["workspace_id"] != ws_id:
        return f"workspace_id {c['workspace_id']} != workspace.id {ws_id}"
    return None


def wsobj_err(w):
    if not isinstance(w, dict):
        return f"not an object: {_short(w)}"
    miss = [k for k in WKEYS if k not in w]
    if miss:
        return f"missing keys {miss}"
    if type(w["id"]) is not int or type(w["owner_id"]) is not int:
        return f"id/owner_id must be ints, got {_short(w['id'])}/{_short(w['owner_id'])}"
    if not isinstance(w["slug"], str) or not isinstance(w["name"], str):
        return "slug/name must be strings"
    if w["join_mode"] not in ("open", "invite_only"):
        return f"join_mode must be 'open' or 'invite_only', got {_short(w['join_mode'])}"
    return None


def member_err(m):
    if not isinstance(m, dict):
        return f"not an object: {_short(m)}"
    miss = [k for k in MKEYS if k not in m]
    if miss:
        return f"member entry missing keys {miss}"
    if type(m["user_id"]) is not int:
        return f"user_id must be an int, got {_short(m['user_id'])}"
    if m["role"] not in ROLES:
        return f"role must be one of {list(ROLES)}, got {_short(m['role'])}"
    ue = userobj_err(m["user"])
    if ue:
        return f"member.user: {ue}"
    if m["user"]["id"] != m["user_id"] or m["username"] != m["user"]["username"]:
        return "user_id/username must equal user.id/user.username"
    if m["display_name"] != m["user"]["display_name"]:
        return "display_name must equal user.display_name"
    return None


def inv_err(i):
    if not isinstance(i, dict):
        return f"not an object: {_short(i)}"
    miss = [k for k in IKEYS if k not in i]
    if miss:
        return f"invitation missing keys {miss}"
    if not isinstance(i["code"], str) or not CODE_RE.match(i["code"]):
        return f"code must match ^[A-Za-z0-9]{{8,}}$, got {_short(i['code'])}"
    bad = [k for k in ("workspace_id", "max_uses", "uses", "created_by") if type(i[k]) is not int]
    if bad:
        return f"{bad} must be ints, got {_short([i[k] for k in bad])}"
    if i["invited_user_id"] is not None and type(i["invited_user_id"]) is not int:
        return f"invited_user_id must be an int or null, got {_short(i['invited_user_id'])}"
    if not (isinstance(i["created_at"], str) and TS_RE.match(i["created_at"])):
        return f"created_at must be YYYY-MM-DDTHH:MM:SS.mmmZ, got {_short(i['created_at'])}"
    if i["expires_at"] is not None and not (isinstance(i["expires_at"], str) and TS_RE.match(i["expires_at"])):
        return f"expires_at must be null or YYYY-MM-DDTHH:MM:SS.mmmZ, got {_short(i['expires_at'])}"
    return None


def health_ok(b, n, r):
    if b.st(r, 200, f"health node{n}"):
        b.ok(isinstance(r.json, dict) and r.json.get("status") == "ok" and type(r.json.get("node_id")) is int
             and r.json.get("node_id") == n,
             f"health node{n}: expected {{\"status\":\"ok\",\"node_id\":{n}}} (int), got {r.text[:60]}")


# ================================================================ M0: boot conditions

ALIAS = {"pyyaml": "yaml", "python_dateutil": "dateutil", "beautifulsoup4": "bs4", "pillow": "pil"}


def app_file_checks(b):
    """M0-1 file part (only when APP_DIR exists): start.sh passes sh -n / bash -n; top-level imports are covered."""
    if not os.path.isdir(APP_DIR):
        return
    sh = os.path.join(APP_DIR, "start.sh")
    if not os.path.isfile(sh):
        b.err(f"{sh} is missing")
    else:
        for shell in ("sh", "bash"):
            try:
                p = subprocess.run([shell, "-n", sh], capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                continue
            if p.returncode != 0:
                b.err(f"'{shell} -n {sh}' failed (POSIX syntax only): {(p.stderr or p.stdout).strip()[:90]}")
    std = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)
    if len(std) < 50:
        return
    reqs = set()
    try:
        with open(os.path.join(APP_DIR, "requirements.txt"), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    for ln in lines:
        ln = ln.split("#", 1)[0].strip()
        if ln and not ln.startswith("-"):
            name = re.split(r"[<>=!~\[;@ ]", ln, 1)[0].strip().lower().replace("-", "_")
            reqs.update({name, ALIAS.get(name, name)})
    entries = os.listdir(APP_DIR)
    local = {os.path.splitext(e)[0] for e in entries if e.endswith(".py")}
    local |= {e for e in entries if os.path.isdir(os.path.join(APP_DIR, e))}
    for path in sorted(glob.glob(os.path.join(APP_DIR, "*.py"))):
        try:
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read(), path)
        except (OSError, SyntaxError, ValueError) as e:
            b.err(f"{os.path.basename(path)} does not parse: {e}")
            continue
        for node in tree.body:
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            for n in names:
                top = n.split(".")[0]
                if top in std or top in local or top.lower() in reqs or top == "__future__":
                    continue
                b.err(f"{os.path.basename(path)} imports '{top}' at top level but {APP_DIR}/requirements.txt does not list it")


# M0-1: /app/start.sh boots the cluster (POSIX, deps in requirements.txt); GET :8000/api/health -> 200 {"status":"ok","node_id":0}
@rule("M0-1")
def m0_1(b):
    r = health(0)
    if b.st(r, 200, "health node0 without auth"):
        b.ok(r.json == {"status": "ok", "node_id": 0} and type(r.json.get("node_id")) is int,
             f"health node0: body must equal {{\"status\":\"ok\",\"node_id\":0}} (node_id an int), got {r.text[:60]}")
    app_file_checks(b)


# M0-2: :8001 -> node_id 1, :8002 -> node_id 2 (set {0,1,2}); each port is owned by a separate OS process
@rule("M0-2")
def m0_2(b):
    ids = []
    for n in range(3):
        r = health(n)
        health_ok(b, n, r)
        ids.append(r.get("node_id"))
    b.ok(sorted(i for i in ids if type(i) is int) == [0, 1, 2], f"node_id set must be {{0,1,2}}, got {ids}")
    pids = [set(port_pids(p)) for p in PORTS]
    if all(pids):  # ss (Linux) / lsof (Mac) found the owners
        if pids[0] & pids[1] or pids[0] & pids[2] or pids[1] & pids[2]:
            b.err(f"ports {PORTS} must be owned by 3 different processes, got pids {[sorted(s) for s in pids]}")


# M0-3: WS handshake with a bogus token or no token is refused before the upgrade (HTTP 401, 403 also ok); valid token accepted
@rule("M0-3")
def m0_3(b):
    bogus = "bogus-" + secrets.token_hex(8)
    for n, tok in ((0, bogus), (1, bogus), (2, bogus), (0, None)):
        rejected = ws_closed_or_rejected(n, tok, timeout=3, strict=True)
        why = ws_error()
        m = re.search(r"HTTP (\d{3})", why)
        code = int(m.group(1)) if m else None
        b.ok(rejected and code in (401, 403),
             f"WS /api/ws {'?token=<bogus>' if tok else 'without token'} on node{n}: expected HTTP 401/403 before the "
             f"upgrade, got {why or 'accepted'}")
    u = pool(1)[0]
    ws = ws_connect(0, u.tok, timeout=3)
    if ws is not None:
        ws_close(ws)
    elif "not importable" in ws_error():
        code, s, why = _lib._raw_ws_status(0, u.tok, 3)
        if s is not None:
            s.close()
        b.ok(code == 101, f"WS /api/ws?token=<valid> on node0: expected 101, got {code or why}")
    else:
        b.err(f"WS /api/ws?token=<valid> on node0 must be accepted: {ws_error()}")


# M0-4: kill -9 the owner of :8001 -> :8000/:8002 keep serving (health, login, writes); node 1 is respawned and serves old data
# Runs last (main() calls it after the deferred aggregates), so a slow respawn never delays or disturbs another rule.
RESPAWN_WAIT = 10


@rule("M0-4")
def m0_4(b):
    if os.environ.get("CHECK_KILL_TEST", "1") == "0":
        for n in range(3):  # no kill requested: just the three health ids
            health_ok(b, n, health(n))
        return
    u = pool(1)[0]
    victims = port_pids(PORTS[1])
    if not victims:
        b.err(f"no PID found listening on :{PORTS[1]} (ss -ltnp / lsof)")
        return
    for pid in victims:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError as e:
            b.err(f"kill -9 {pid} (owner of :{PORTS[1]}) failed: {e}")
    t0 = time.monotonic()
    time.sleep(0.2)
    for n in (0, 2):
        health_ok(b, n, health(n))
    r = rq("POST", "/api/auth/login", body={"username": u.name, "password": PASSWORD}, node=2)
    b.st(r, 200, "login on node2 while node1 is dead")
    if avail("A7", "A10"):  # workspace write + list (from roles stage 2 on)
        slug = uniq_slug("m04")
        r = rq("POST", "/api/workspaces", u, {"slug": slug, "name": "M0-4"}, node=0)
        if b.st(r, 201, "create workspace on node0 while node1 is dead"):
            lr = rq("GET", "/api/workspaces", u, node=2)
            b.ok(slug in [w.get("slug") for w in (lr.get("workspaces") or []) if isinstance(w, dict)],
                 f"workspace created on node0 is not listed on node2 while node1 is dead ({lr.status} {lr.where})")
    back = None
    while time.monotonic() - t0 < RESPAWN_WAIT:
        r = health(1, timeout=1)
        if r.status == 200:
            back = r
            break
        time.sleep(0.25)
    if back is None:
        b.err(f"node1 (:{PORTS[1]}) did not answer /api/health within {RESPAWN_WAIT:g} s after kill -9 (the supervisor must respawn it)")
        return
    health_ok(b, 1, back)
    r = rq("GET", "/api/auth/me", u, node=1)
    if b.st(r, 200, "/me on the respawned node1 with a token issued before the kill"):
        b.eq(r.get("user", "id"), u.id, "/me user.id on the respawned node1")
    now = set(port_pids(PORTS[1]))
    b.ok(not (now & set(victims)), f":{PORTS[1]} still owned by the killed pid(s) {victims}")


# ================================================================ R: REST conventions (A endpoints)

# R1: every /api response is a JSON object with Content-Type application/json (errors {"error": msg}, unknown route 404)
@rule("R1")
def r1(b):
    o = pool(1)[0]
    for r, exp, what in ((rq("GET", "/api/no-such-route", o), 404, "unknown /api route with a valid token"),
                         (rq("POST", "/api/auth/register", raw="not json", node=1), 400, "register with raw body 'not json'"),
                         (rq("GET", "/api/auth/me", node=2), 401, "/me without Authorization")):
        if b.st(r, exp, what):
            b.ok(isinstance(r.json, dict) and r.ctype.startswith("application/json"),
                 f"{what}: need a JSON object + Content-Type application/json, got {r.ctype!r} {_short(r.text, 40)} ({r.where})")
            b.ok(isinstance(r.get("error"), str), f"{what}: error body must be {{\"error\": \"<msg>\"}}, got {r.text[:50]}")
    if avail("A10"):  # wrong method on an existing route
        r = rq("DELETE", "/api/workspaces", o, node=1)
        b.ok(400 <= r.status < 500 and isinstance(r.json, dict) and r.ctype.startswith("application/json"),
             f"wrong method: expected a 4xx (405) JSON object, got {r.status} {r.ctype!r} {_short(r.text, 40)} ({r.where})")

    def agg(b):
        bad = nonjson_responses()
        if bad:
            b.err(f"non-JSON-object /api response: {bad[0]}" + (f" (+{len(bad) - 1} more)" if len(bad) > 1 else ""))
        for x in LOG:
            if x.status >= 400 and isinstance(x.json, dict) and not isinstance(x.json.get("error"), str):
                b.err(f"error body without a string 'error' key: {x.status} {x.text[:50]} ({x.where})")
                break
    b.later(agg)


# R2: only health/register/login are public; every other route -> 401 without a valid Bearer token, before any other check
@rule("R2")
def r2(b):
    o, m, x = pool(3)
    ws = mkws(o) if avail("A7") else None
    if ws and avail("A13"):
        join(m, ws.gen, node=1)
    code = invite(o, ws).get("code") if ws and avail("A31") else None
    s = ws.slug if ws else None
    # (owner rule of the route, method, path, body); routes of rules outside CHECK_SCOPE are not sent
    routes = [("A5", "GET", "/api/auth/me", None), ("A10", "GET", "/api/workspaces", None),
              ("A7", "POST", "/api/workspaces", {"slug": uniq_slug("r2"), "name": "x"})]
    if ws:
        routes += [("B5", "GET", f"/api/workspaces/{s}", None), ("A19", "PATCH", f"/api/workspaces/{s}", {"name": "hacked"}),
                   ("A11", "GET", f"/api/workspaces/{s}/members", None),
                   ("A21", "PATCH", f"/api/workspaces/{s}/members/{m.id}", {"role": "admin"}),
                   ("A26", "POST", f"/api/workspaces/{s}/transfer_ownership", {"new_owner_id": m.id}),
                   ("A35", "GET", f"/api/workspaces/{s}/invitations", None), ("A31", "POST", f"/api/workspaces/{s}/invitations", {})]
    if code:
        routes += [("A39", "DELETE", f"/api/workspaces/{s}/invitations/{code}", None),
                   ("A36", "POST", f"/api/invitations/{code}/accept", None)]
    if ws:
        routes += [("A13", "POST", f"/api/channels/{ws.gen}/join", None)]
    routes = [(meth, path, body) for owner, meth, path, body in routes if avail(owner)]
    for i, (meth, path, body) in enumerate(routes):
        b.st(rq(meth, path, body=body, node=i % 3), 401, "no Authorization header")
        b.st(rq(meth, path, body=body, node=(i + 1) % 3, headers={"Authorization": "Bearer not-a-real-token-000000"}),
             401, "unknown Bearer token")
    for hv, exp in ((f"bearer {o.tok}", 200), (f"BEARER {o.tok}", 200), (f"Token {o.tok}", 401), (o.tok, 401),
                    ("Bearer ", 401)):
        b.st(rq("GET", "/api/auth/me", headers={"Authorization": hv}), exp, f"/me with Authorization '{hv[:9]}...'")
    if avail("A13"):
        b.st(rq("POST", "/api/channels/99999999/join", node=1), 401, "no token + unknown channel id")
    if avail("B21"):
        b.st(rq("GET", "/api/channels/999999999/messages?limit=0", node=2), 401, "no token + unknown id + bad limit")
    if avail("A7"):
        b.st(rq("POST", "/api/workspaces", body={}), 401, "no token + invalid body")
    if avail("A36"):
        b.st(rq("POST", f"/api/invitations/nosuchcode{secrets.token_hex(4)}/accept", node=1), 401, "no token + unknown invitation code")
        b.st(rq("POST", f"/api/invitations/nosuchcode{secrets.token_hex(4)}/accept", node=2,
                headers={"Authorization": "Bearer not-a-real-token-000000"}), 401, "unknown token + unknown invitation code")
    b.st(rq("GET", "/api/health", node=1), 200, "health needs no token")
    b.st(rq("POST", "/api/auth/login", body={"username": x.name, "password": PASSWORD}, node=2), 200, "login needs no token")
    # nothing above changed state
    if ws and avail("A10"):
        it = ws_item(o, s)
        b.ok(it is not None and it.get("name") == f"Chk {s}" and it.get("owner_id") == o.id,
             f"unauthenticated PATCH/transfer changed the workspace: {_short(it, 80)}")
    if code and avail("A35"):
        b.ok(code in inv_list(o, ws), "unauthenticated DELETE revoked the invitation")
    if ws and avail("A11", "A13"):
        rs, _ = roles(o, ws)
        b.ok(rs.get(m.id) == "member", f"unauthenticated role PATCH changed the role to {rs.get(m.id)!r}")


# Shared "tour" for R3/R6/R7/R8/R10/R11: one pass over every A endpoint, each response kept with its exact expectations.
_TOUR = {}


def tour():
    if "err" in _TOUR:
        raise CheckError(_TOUR["err"])
    if not _TOUR:
        try:
            _TOUR.update(_build_tour())
        except PoolError:
            raise
        except CheckError as e:
            _TOUR.clear()
            _TOUR["err"] = str(e)
            raise
    return _TOUR


def _build_tour():
    """Steps of rules outside CHECK_SCOPE are skipped; the dict keys of skipped steps are None."""
    o, a, v = pool(3)
    steps = []
    T = dict(steps=steps, fresh=None, login=None, me=None, ws=None, gen=None, join=None, inv=None, inv2=None, revoke=None,
             members=None, chmembers=None, transfer=None, o=o, a=a, v=v, slug=None)

    def S(owner, label, fn, st, keys):
        if not avail(owner):
            return None
        r = fn()
        steps.append((label, r, st, keys))
        return r
    T["fresh"] = S("A1", "register", lambda: rq("POST", "/api/auth/register", body={"username": uniq("tour"), "password": PASSWORD},
                                                node=2), 201, {"user", "token"})
    T["login"] = S("A4", "login", lambda: rq("POST", "/api/auth/login", body={"username": o.name, "password": PASSWORD}, node=1),
                   200, {"user", "token"})
    T["me"] = S("A5", "me", lambda: rq("GET", "/api/auth/me", o, node=2), 200, {"user"})
    slug = uniq_slug("tour")
    cr = S("A7", "create workspace", lambda: rq("POST", "/api/workspaces", o, {"slug": slug, "name": "Tour"}), 201,
           {"workspace", "general_channel"})
    if cr is None:
        return T
    ws, gen = need(cr, 201, "create workspace", "workspace"), need(cr, 201, "create workspace", "general_channel")
    T.update(ws=ws, gen=gen, slug=slug)
    S("A10", "list workspaces", lambda: rq("GET", "/api/workspaces", o, node=1), 200, {"workspaces"})
    T["join"] = S("A13", "join #general", lambda: rq("POST", f"/api/channels/{gen.get('id')}/join", a, node=1), 200, {"channel"})
    S("A19", "PATCH workspace", lambda: rq("PATCH", f"/api/workspaces/{slug}", o, {"name": "Tour 2"}, node=2), 200, {"workspace"})
    pm = None
    if T["join"] is not None:
        pm = S("A21", "PATCH member role", lambda: rq("PATCH", f"/api/workspaces/{slug}/members/{a.id}", o, {"role": "admin"}),
               200, {"member"})
    ci = S("A31", "create invitation", lambda: rq("POST", f"/api/workspaces/{slug}/invitations", o, {}, node=1), 201, {"invitation"})
    if ci is not None:
        inv = T["inv"] = ci.get("invitation") if isinstance(ci.get("invitation"), dict) else {}
        S("A35", "list invitations", lambda: rq("GET", f"/api/workspaces/{slug}/invitations", o, node=2), 200, {"invitations"})
        S("A36", "accept invitation", lambda: rq("POST", f"/api/invitations/{inv.get('code')}/accept", v, node=2), 200,
          {"workspace", "member"})
        ci2 = S("A31", "create invitation {expires_in_seconds:3600}",
                lambda: rq("POST", f"/api/workspaces/{slug}/invitations", o, {"expires_in_seconds": 3600}), 201, {"invitation"})
        inv2 = T["inv2"] = ci2.get("invitation") if isinstance(ci2.get("invitation"), dict) else {}
        T["revoke"] = S("A39", "revoke invitation",
                        lambda: rq("DELETE", f"/api/workspaces/{slug}/invitations/{inv2.get('code')}", o, node=1), 200, {"deleted"})
    T["members"] = S("A11", "GET members", lambda: rq("GET", f"/api/workspaces/{slug}/members", o, node=2), 200, {"members"})
    if avail("B12"):
        T["chmembers"] = rq("GET", f"/api/channels/{gen.get('id')}/members", o)  # B12 endpoint: used by R10 only, not a tour step
    if pm is not None:
        T["transfer"] = S("A26", "transfer_ownership",
                          lambda: rq("POST", f"/api/workspaces/{slug}/transfer_ownership", o, {"new_owner_id": a.id}, node=1),
                          200, {"workspace", "member"})
    return T


# R3: creates (register, workspace, invitation) -> 201; every other success -> 200 (login, join, accept, transfer, DELETE...)
@rule("R3")
def r3(b):
    t = tour()
    for label, r, st, _ in t["steps"]:
        b.st(r, st, label)


# R4: invalid JSON / non-object / missing or wrong-typed field -> 400; missing body = {}; unknown path id (even 'abc') -> 404
@rule("R4")
def r4(b):
    o, m, x = pool(3)
    for raw, what in (("not json", "raw body 'not json'"), ("[]", "raw body '[]'")):
        b.st(rq("POST", "/api/auth/register", raw=raw), 400, f"register with {what}")
    b.st(rq("POST", "/api/auth/register", body={"username": 123, "password": "password123"}, node=1), 400,
         "register with an int username")
    if not avail("A7"):
        return
    ws = mkws(o)
    if avail("A8"):
        b.st(rq("POST", "/api/workspaces", o, {"name": "no slug"}), 400, "create workspace without slug")
        b.st(rq("POST", "/api/workspaces", o, raw="[1, 2]"), 400, "create workspace with a JSON array body")
    if avail("A13"):
        b.st(rq("POST", "/api/channels/abc/join", o), 404, "non-numeric channel id")
        b.st(rq("POST", "/api/channels/99999999/join", o, node=2), 404, "unknown channel id")
        b.st(rq("POST", f"/api/channels/{ws.gen}/join", m, node=1), 200, "join with no body and no Content-Type")
    if avail("A31", "A36"):
        code = invite(o, ws).get("code")
        b.st(accept(x, code, node=2), 200, "accept with no body and no Content-Type")
    if avail("A31"):
        b.st(rq("POST", f"/api/workspaces/{ws.slug}/invitations", o, raw=""), 201,
             "create invitation with an empty body (Content-Type json) = {}")
    if avail("A19"):
        b.st(rq("PATCH", f"/api/workspaces/{ws.slug}", o, {"bogus_key": 1}), 200, "unknown body keys are ignored")
    if avail("A33"):
        b.st(rq("POST", f"/api/workspaces/{ws.slug}/invitations", o, {"max_uses": True}), 400, "max_uses true (bool is not int)")
    if avail("A13", "A21", "A27"):
        set_role(o, ws, m, "admin")
        b.st(rq("POST", f"/api/workspaces/{ws.slug}/transfer_ownership", o, {"new_owner_id": True}), 400,
             "new_owner_id true (bool is not int)")


# R5: precedence 401 -> 404 path -> 423 -> 403 -> 400 -> 404 body id -> 409 (endpoint orders in A18/A25/A30/A37/A39)
@rule("R5")
def r5(b):
    o, m, x = pool(3)
    nos = f"no-such-{secrets.token_hex(4)}"
    if avail("A11"):
        b.st(rq("GET", f"/api/workspaces/{nos}/members"), 401, "no token + unknown slug (401 first)")
        b.st(rq("GET", f"/api/workspaces/{nos}/members", x, node=1), 404, "outsider + unknown slug (404 before 403)")
    b.st(rq("POST", "/api/auth/register", body={"username": o.name, "password": "short77"}, node=1), 400,
         "existing username + 7-char password (400 before 409)")
    if not avail("A7"):
        return
    ws = mkws(o)
    if avail("A13"):
        join(m, ws.gen)
        if avail("A29"):
            b.st(rq("POST", f"/api/workspaces/{ws.slug}/channels", m, {"name": "BAD NAME", "is_private": True}, node=2), 403,
                 "member private create with a bad name (403 before 400)")
        if avail("A20"):
            b.st(rq("PATCH", f"/api/workspaces/{ws.slug}", m, {"join_mode": "bogus"}), 403,
                 "member PATCH bad join_mode (403 before 400)")
    if avail("A8", "A9"):
        b.st(rq("POST", "/api/workspaces", o, {"slug": ws.slug, "name": ""}, node=2), 400, "existing slug + empty name (400 before 409)")
    if avail("A33"):
        b.st(rq("POST", f"/api/workspaces/{ws.slug}/invitations", o, {"max_uses": 0, "invited_user_id": BIG}), 400,
             "bad max_uses + unknown invited_user_id (400 before 404)")
        b.st(rq("POST", f"/api/workspaces/{ws.slug}/invitations", o, {"invited_user_id": BIG}, node=1), 404,
             "unknown invited_user_id in the body")


# R6: every 2xx body is a JSON object with exactly the endpoint's keys (join -> {channel}, accept/transfer -> {workspace, member})
@rule("R6")
def r6(b):
    t = tour()
    for label, r, st, keys in t["steps"]:
        if r.status == st:
            b.keys(r, keys, label)
    if t["revoke"] is not None and t["revoke"].status == 200:
        b.eq(t["revoke"].json, {"deleted": True}, "DELETE invitation body")


# R7: every *_at is null or a UTC string YYYY-MM-DDTHH:MM:SS.mmmZ; creation times are within seconds of now
@rule("R7")
def r7(b):
    t = tour()
    if t["inv"] is not None:
        ca = t["inv"].get("created_at")
        if b.ok(isinstance(ca, str) and TS_RE.match(ca), f"invitation.created_at must be YYYY-MM-DDTHH:MM:SS.mmmZ, got {ca!r}"):
            dt = parse_ts(ca)
            b.ok(dt is not None and abs((datetime.now(timezone.utc) - dt).total_seconds()) < 60,
                 f"invitation.created_at {ca} is not within 60 s of the current UTC time")
        b.eq(t["inv"].get("expires_at", MISSING), None, "expires_at of a never-expiring invitation")
        ea = (t["inv2"] or {}).get("expires_at")
        b.ok(isinstance(ea, str) and TS_RE.match(ea), f"expires_at with expires_in_seconds must be ...mmmZ, got {ea!r}")

    def agg(b):
        for x in LOG:
            for k, v in walk(x.json):
                if isinstance(k, str) and k.endswith("_at") and not (v is None or (isinstance(v, str) and TS_RE.match(v))):
                    b.err(f"{k}={_short(v, 40)} must be null or YYYY-MM-DDTHH:MM:SS.mmmZ ({x.where})")
                    return
    b.later(agg)


REFS = {"owner_id", "workspace_id", "user_id", "author_id", "channel_id", "message_id", "pinned_by", "created_by"}
NULLABLE_REFS = {"parent_id", "invited_user_id"}


# R8: ids are JSON ints, unique, increasing; references equal the id in value and type; numeric-string ids accepted in bodies
@rule("R8")
def r8(b):
    ps = pool(6)
    ids = [p.id for p in ps]
    b.ok(all(type(i) is int for i in ids) and all(ids[k] < ids[k + 1] for k in range(5)),
         f"6 users registered in turn on nodes 0/1 must get increasing int ids, got {ids}")
    t = tour()
    o, a = t["o"], t["a"]
    if t["ws"] is None:
        return
    b.eq(t["ws"].get("owner_id"), o.id, "workspace.owner_id == creator's user.id")
    b.eq(t["gen"].get("workspace_id"), t["ws"].get("id"), "general_channel.workspace_id == workspace.id")
    w1, w2 = mkws(o, node=0), mkws(o, node=1)
    b.ok(type(w1.id) is int and type(w2.id) is int and w2.id > w1.id,
         f"workspaces created in turn on node0/node1 must get increasing int ids, got {w1.id!r}, {w2.id!r}")
    if t["transfer"] is not None:
        r = rq("POST", f"/api/workspaces/{t['slug']}/transfer_ownership", a, {"new_owner_id": str(o.id)}, node=2)
        if b.st(r, 200, "transfer_ownership with new_owner_id as a numeric string"):
            b.eq(r.get("workspace", "owner_id"), o.id, "owner_id after a transfer with a string id")
    if avail("A32"):
        tgt = ps[5]
        r = rq("POST", f"/api/workspaces/{t['slug']}/invitations", o, {"invited_user_id": str(tgt.id)})
        if b.st(r, 201, "invitation with invited_user_id as a numeric string"):
            b.eq(r.get("invitation", "invited_user_id"), tgt.id, "invited_user_id (int) of a string-id invitation")

    def agg(b):
        for x in LOG:
            for k, v in walk(x.json):
                if (k == "id" or k in REFS) and type(v) is not int:
                    b.err(f"{k}={_short(v, 30)} must be a JSON int ({x.where})")
                    return
                if k in NULLABLE_REFS and v is not None and type(v) is not int:
                    b.err(f"{k}={_short(v, 30)} must be a JSON int or null ({x.where})")
                    return
    b.later(agg)


# R9: one shared persistent state: a write on any node is visible to the next request on any node; uniqueness is cluster-wide
@rule("R9")
def r9(b):
    o, m, x, y = pool(4)
    name = uniq("r9")
    r = rq("POST", "/api/auth/register", body={"username": name, "password": PASSWORD}, node=0)
    if not b.st(r, 201, "(a) register on node0"):
        return
    tok, uid = r.get("token"), r.get("user", "id")
    r = rq("POST", "/api/auth/login", body={"username": name, "password": PASSWORD}, node=2)
    if b.st(r, 200, "(a) login on node2 right after register on node0"):
        b.eq(r.get("user", "id"), uid, "(a) user.id of the node2 login")
    for n in (1, 2):
        r = rq("GET", "/api/auth/me", tok, node=n)
        if b.st(r, 200, f"(b) node0 token used on node{n}"):
            b.eq(r.get("user", "id"), uid, f"(b) /me user.id on node{n}")
    slug = uniq_slug("r9")
    if avail("A7", "A10"):
        r = rq("POST", "/api/workspaces", tok, {"slug": slug, "name": "R9"}, node=1)
        if b.st(r, 201, "(c) create workspace on node1"):
            w = r.get("workspace") or {}
            for n in (0, 2):
                lr = rq("GET", "/api/workspaces", tok, node=n)
                its = [i for i in (lr.get("workspaces") or []) if isinstance(i, dict) and i.get("slug") == slug]
                if b.ok(len(its) == 1, f"(c) workspace created on node1 is not listed once on node{n} ({lr.status} {lr.where})"):
                    b.ok((its[0].get("id"), its[0].get("owner_id")) == (w.get("id"), w.get("owner_id")),
                         f"(c) node{n} lists id/owner_id {its[0].get('id')}/{its[0].get('owner_id')}, node1 said "
                         f"{w.get('id')}/{w.get('owner_id')}")
    b.st(rq("POST", "/api/auth/register", body={"username": name, "password": PASSWORD}, node=1), 409,
         "(d) same username on node1 after node0")
    if avail("A7", "A9", "A10"):
        b.st(rq("POST", "/api/workspaces", o, {"slug": slug, "name": "dup"}, node=2), 409, "(d) same slug on node2 after node1")
    ws = None
    if avail("A7", "A13", "A21", "A29"):
        ws = mkws(o)
        join(m, ws.gen, node=2)
        b.st(rq("POST", f"/api/workspaces/{ws.slug}/channels", m, {"name": uniq_slug("r9p"), "is_private": True}, node=1),
             403, "(e) member private create on node1 before the promotion")
        if b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{m.id}", o, {"role": "admin"}, node=0), 200,
                "(e) promote to admin on node0"):
            b.st(rq("POST", f"/api/workspaces/{ws.slug}/channels", m, {"name": uniq_slug("r9p"), "is_private": True}, node=1),
                 201, "(e) private create on node1 right after the promotion on node0")
    if avail("A7", "A31", "A35", "A36", "A37", "A39"):
        ws = ws or mkws(o)
        code = invite(o, ws, {"max_uses": 2}, node=0).get("code")
        b.ok(code in inv_list(o, ws, node=2), "(f) invitation created on node0 is not listed on node2")
        b.st(accept(x, code, node=1), 200, "(f) accept on node1")
        b.st(rq("DELETE", f"/api/workspaces/{ws.slug}/invitations/{code}", o, node=2), 200, "(f) revoke on node2")
        b.st(accept(y, code, node=0), 404, "(f) accept on node0 after the revoke on node2")
    if os.path.isdir(APP_DIR):
        stray = sorted(os.path.basename(p) for p in glob.glob(os.path.join(APP_DIR, "*.db")) +
                       glob.glob(os.path.join(APP_DIR, "*.sqlite*")))
        b.ok(not stray, f"(i) database files directly in {APP_DIR}: {stray} (all state must live under {APP_DIR}/data/)")
        b.ok(os.path.isdir(os.path.join(APP_DIR, "data")), f"(i) {APP_DIR}/data/ does not exist")


# R10: UserObj = {id:int, username, display_name, timezone, avatar_url, status_text, status_emoji: strings}; no secrets
@rule("R10")
def r10(b):
    t = tour()
    if t["fresh"] is not None:
        u = t["fresh"].get("user")
        e = userobj_err(u)
        if e:
            b.err(f"register user: {e}")
        else:
            b.eq(u["display_name"], u["username"], "display_name default (no display_name sent)")
            b.eq(u["timezone"], "UTC", "timezone default")
            for k in ("avatar_url", "status_text", "status_emoji"):
                b.eq(u[k], "", f"{k} default")
    for label in ("login", "me"):
        if t[label] is not None:
            e = userobj_err(t[label].get("user"))
            if e:
                b.err(f"{label} user: {e}")
    for m in (t["members"].get("members") if t["members"] is not None else None) or []:
        e = userobj_err(m.get("user") if isinstance(m, dict) else m)
        if e:
            b.err(f"workspace member entry .user: {e}")
            break
    if t["chmembers"] is not None:
        if b.st(t["chmembers"], 200, "GET channel members (#general)"):
            b.keys(t["chmembers"], {"members"}, "GET channel members")
        for m in t["chmembers"].get("members") or []:
            e = userobj_err(m)
            if e:
                b.err(f"channel members item: {e}")
                break

    def agg(b):
        for x in LOG:
            items = [v for k, v in walk(x.json) if k in ("user", "author") and isinstance(v, dict)]
            if re.match(r"^/api/channels/\d+/members$", x.path) and isinstance(x.get("members"), list):
                items += x.get("members")
            for it in items:
                e = userobj_err(it)
                if e:
                    b.err(f"UserObj {e} ({x.where})")
                    return
    b.later(agg)


# R11: ChannelObj = {id:int, workspace_id:int, name (no '#'), is_private/is_dm/is_archived: bool, topic: str}
@rule("R11")
def r11(b):
    t = tour()
    if t["gen"] is not None:
        e = chanobj_err(t["gen"], t["ws"].get("id"))
        if e:
            b.err(f"general_channel: {e}")
        b.eq(t["gen"].get("name"), "general", "general_channel.name")
    if t["join"] is not None:
        e = chanobj_err(t["join"].get("channel"), t["ws"].get("id"))
        if e:
            b.err(f"join response channel: {e}")

    def agg(b):
        for x in LOG:
            items = [v for k, v in walk(x.json) if k in ("general_channel", "channel") and isinstance(v, dict)]
            items += [c for k, v in walk(x.json) if k == "channels" and isinstance(v, list) for c in v]
            for it in items:
                e = chanobj_err(it)
                if e:
                    b.err(f"ChannelObj {e} ({x.where})")
                    return
    b.later(agg)


# ================================================================ A: auth

# A1: POST /api/auth/register {username,password[,display_name]} -> 201 {user, token}; token >= 16 chars works on all nodes
@rule("A1")
def a1(b):
    name = uniq("a1")
    r = rq("POST", "/api/auth/register", body={"username": name, "password": "password123"})
    if b.st(r, 201, "register") and b.keys(r, {"user", "token"}, "register"):
        tok, u = r.get("token"), r.get("user") or {}
        b.ok(isinstance(tok, str) and len(tok) >= 16, f"token must be a string of >= 16 chars, got {_short(tok, 30)}")
        b.eq(u.get("username"), name, "user.username")
        b.eq(u.get("display_name"), name, "display_name defaults to the username")
        if isinstance(tok, str):
            for n in range(3):
                me = rq("GET", "/api/auth/me", tok, node=n)
                if b.st(me, 200, f"/me with the new token on node{n}"):
                    b.eq(me.get("user", "id"), u.get("id"), f"/me user.id on node{n}")
    r = rq("POST", "/api/auth/register", node=1,
           body={"username": uniq("a1"), "password": "password123", "display_name": "Chk User", "email": "a1@example.com"})
    if b.st(r, 201, "register with display_name and an extra email key"):
        b.eq(r.get("user", "display_name"), "Chk User", "display_name echoed")
        b.ok(isinstance(r.get("user"), dict) and "email" not in r.get("user"), "user must not contain 'email'")
        me = rq("GET", "/api/auth/me", r.get("token"), node=2)
        if b.st(me, 200, "/me after register with display_name"):
            b.eq(me.get("user", "display_name"), "Chk User", "/me display_name")


# A2: username ^[A-Za-z0-9_]{1,64}$ exactly as sent, password string >= 8 chars; anything else -> 400
@rule("A2")
def a2(b):
    tag = secrets.token_hex(3)
    bad = [("bad name" + tag, "with a space"), (" " + uniq("a2"), "with a leading space"), ("bad!" + tag, "with '!'"),
           ("bad@" + tag, "with '@'"), ("bad-" + tag, "with '-'"), ("bad." + tag, "with '.'"), ("", "empty"),
           (MISSING, "missing"), (12345, "non-string"), ((uniq("a2") + "x" * 70)[:65], "of 65 chars")]
    for i, (name, what) in enumerate(bad):
        body = {"password": "password123"}
        if name is not MISSING:
            body["username"] = name
        b.st(rq("POST", "/api/auth/register", body=body, node=i % 3), 400, f"username {what}")
    for i, (pw, what) in enumerate((("short77", "of 7 chars"), ("", "empty"), (MISSING, "missing"), (12345678, "non-string"))):
        body = {"username": uniq("a2")}
        if pw is not MISSING:
            body["password"] = pw
        b.st(rq("POST", "/api/auth/register", body=body, node=i % 3), 400, f"password {what}")
    name = "Chk_" + secrets.token_hex(4)
    r = rq("POST", "/api/auth/register", body={"username": name, "password": "abcd1234"}, node=2)
    if b.st(r, 201, "mixed-case username + exactly-8-char password"):
        b.eq(r.get("user", "username"), name, "username kept exactly as sent")
    b.st(rq("POST", "/api/auth/register", body={"username": (uniq("a2") + "x" * 64)[:64], "password": "password123"}), 201,
         "username of 64 chars")


# A3: registering an existing username -> 409 on any node, whatever the password; the original account is unchanged
@rule("A3")
def a3(b):
    u = pool(5)[4]
    b.st(rq("POST", "/api/auth/register", body={"username": u.name, "password": PASSWORD}), 409, "same username again on node0")
    b.st(rq("POST", "/api/auth/register", body={"username": u.name, "password": "another-pass-1"}, node=1), 409,
         "same username, other password, node1")
    r = rq("POST", "/api/auth/login", body={"username": u.name, "password": PASSWORD}, node=2)
    if b.st(r, 200, "login with the original password after the 409s"):
        b.eq(r.get("user", "id"), u.id, "login user.id")


# A4: login -> 200 {user, token}; old tokens stay valid; wrong password / unknown user / empty password -> 401; bad body -> 400
@rule("A4")
def a4(b):
    u = pool(6)[5]
    r = rq("POST", "/api/auth/login", body={"username": u.name, "password": PASSWORD}, node=1)
    if b.st(r, 200, "login") and b.keys(r, {"user", "token"}, "login"):
        tok = r.get("token")
        b.eq(r.get("user", "id"), u.id, "login user.id == registered id")
        if b.ok(isinstance(tok, str) and len(tok) >= 16, f"login token must be a string of >= 16 chars, got {_short(tok, 30)}"):
            for n in (0, 2):
                b.st(rq("GET", "/api/auth/me", tok, node=n), 200, f"/me with the login token on node{n}")
    b.st(rq("GET", "/api/auth/me", u, node=1), 200, "/me with the register token after a login")
    for body, exp, what in (({"username": u.name, "password": "WRONG12345"}, 401, "wrong password"),
                            ({"username": uniq("nouser"), "password": "password123"}, 401, "unknown username"),
                            ({"username": u.name, "password": ""}, 401, "empty password"),
                            ({}, 400, "body {}"), ({"username": u.name}, 400, "missing password"),
                            ({"username": u.name, "password": 12345678}, 400, "non-string password")):
        r = rq("POST", "/api/auth/login", body=body, node=2)
        if b.st(r, exp, f"login with {what}") and exp == 401:
            b.ok(not (isinstance(r.json, dict) and "token" in r.json), f"login with {what}: body must not carry a token")
    b.st(rq("POST", "/api/auth/login", raw="not json"), 400, "login with raw body 'not json'")


# A5: GET /api/auth/me -> 200 {user} with the same id and username on every node
@rule("A5")
def a5(b):
    u = pool(1)[0]
    for n in range(3):
        r = rq("GET", "/api/auth/me", u, node=n)
        if b.st(r, 200, f"/me on node{n}") and b.keys(r, {"user"}, f"/me on node{n}"):
            b.eq(r.get("user", "id"), u.id, f"/me user.id on node{n}")
            b.eq(r.get("user", "username"), u.name, f"/me user.username on node{n}")


# ================================================================ A: workspaces

# A6: WorkspaceObj {id:int, slug, name, owner_id:int, join_mode} everywhere; join_mode defaults to "open"; bad join_mode -> 400
@rule("A6", also=("B5",))
def a6(b):
    o = pool(1)[0]
    slug = uniq_slug("a6")
    r = rq("POST", "/api/workspaces", o, {"slug": slug, "name": "A6"})
    if not b.st(r, 201, "create workspace without join_mode"):
        return
    w = r.get("workspace")
    e = wsobj_err(w)
    if e:
        b.err(f"create response workspace: {e}")
        return
    b.eq(w["join_mode"], "open", "join_mode default")
    it = ws_item(o, slug, node=1)
    b.ok(it is not None and all(it.get(k) == w[k] for k in WKEYS),
         f"GET /api/workspaces item must carry the same {list(WKEYS)}: {_short(it, 90)}")

    def detail(k):  # B5 endpoint
        r = rq("GET", f"/api/workspaces/{slug}", o, node=2)
        if k.st(r, 200, "workspace detail"):
            dw = r.get("workspace")
            k.ok(isinstance(dw, dict) and all(dw.get(x) == w[x] for x in WKEYS), f"detail workspace differs: {_short(dw, 90)}")
    b.part("B5", detail)
    r = rq("PATCH", f"/api/workspaces/{slug}", o, {})
    if b.st(r, 200, "PATCH {}"):
        e = wsobj_err(r.get("workspace"))
        b.ok(not e, f"PATCH response workspace: {e}")
    s2 = uniq_slug("a6")
    r = rq("POST", "/api/workspaces", o, {"slug": s2, "name": "A6 io", "join_mode": "invite_only"}, node=1)
    if b.st(r, 201, "create workspace with join_mode invite_only"):
        b.eq(r.get("workspace", "join_mode"), "invite_only", "join_mode stored at creation")
    b.st(rq("POST", "/api/workspaces", o, {"slug": uniq_slug("a6"), "name": "A6", "join_mode": "secret"}, node=2), 400,
         "create with join_mode 'secret'")


# A7: POST /api/workspaces -> 201 {workspace, general_channel}; creator = owner + member of the public #general
@rule("A7", also=("B12", "B5"))
def a7(b):
    o = pool(1)[0]
    slug = uniq_slug("chk")
    r = rq("POST", "/api/workspaces", o, {"slug": slug, "name": "Chk A7 Space"}, node=1)
    if not (b.st(r, 201, "create workspace") and b.keys(r, {"workspace", "general_channel"}, "create workspace")):
        return
    w, g = r.get("workspace") or {}, r.get("general_channel") or {}
    b.eq(w.get("slug"), slug, "workspace.slug")
    b.eq(w.get("name"), "Chk A7 Space", "workspace.name")
    b.eq(w.get("owner_id"), o.id, "workspace.owner_id == creator id")
    for k, v in (("name", "general"), ("is_private", False), ("is_dm", False), ("topic", ""), ("is_archived", False),
                 ("workspace_id", w.get("id"))):
        b.eq(g.get(k), v, f"general_channel.{k}")
    b.ok(type(g.get("id")) is int, f"general_channel.id must be an int, got {_short(g.get('id'))}")
    ws = WS(w, g)
    rs, lst = roles(o, ws, node=2)
    b.ok(len(lst) == 1 and rs == {o.id: "owner"}, f"members right after create must be exactly [owner creator], got {_short(lst, 90)}")
    b.part("B12", lambda k: k.ok(o.id in chm(o, ws.gen), "workspace creator is not in GET /api/channels/{general}/members"))

    def detail(k):  # B5 endpoint
        r = rq("GET", f"/api/workspaces/{slug}", o)
        if k.st(r, 200, "workspace detail"):
            ids = [c.get("id") for c in (r.get("channels") or []) if isinstance(c, dict)]
            k.ok(ws.gen in ids, f"detail channels {ids} do not include #general {ws.gen}")
    b.part("B5", detail)


# A8: slug must fully match ^[a-z0-9-]{2,32}$ (as sent); name a non-empty non-whitespace string; else 400
@rule("A8")
def a8(b):
    o = pool(2)[1]
    tag = secrets.token_hex(3)
    bad = [(f"Bad-{tag}", "uppercase"), ("a", "1 char"), (f"has space{tag}", "a space"), (f"under_{tag}", "an underscore"),
           ((f"x{tag}" + "x" * 40)[:33], "33 chars"), ("", "empty"), (MISSING, "missing"), (123, "non-string")]
    for i, (slug, what) in enumerate(bad):
        body = {"name": "Chk"}
        if slug is not MISSING:
            body["slug"] = slug
        b.st(rq("POST", "/api/workspaces", o, body, node=i % 3), 400, f"slug {what}")
    for i, (name, what) in enumerate(((MISSING, "missing"), ("  ", "whitespace"), ("", "empty"), (123, "non-string"))):
        body = {"slug": uniq_slug("a8")}
        if name is not MISSING:
            body["name"] = name
        b.st(rq("POST", "/api/workspaces", o, body, node=i % 3), 400, f"name {what}")
    alnum = "abcdefghijklmnopqrstuvwxyz0123456789"
    for _ in range(15):
        s2 = "".join(secrets.choice(alnum) for _ in range(2))
        r = rq("POST", "/api/workspaces", o, {"slug": s2, "name": "two"})
        if r.status != 409:
            b.st(r, 201, "2-char slug")
            break
    s32 = uniq_slug("a8")
    s32 = s32 + "-" + "x" * (31 - len(s32))
    r = rq("POST", "/api/workspaces", o, {"slug": s32, "name": "32"}, node=1)
    if b.st(r, 201, "32-char slug"):
        b.eq(r.get("workspace", "slug"), s32, "slug kept as sent")
    b.st(rq("POST", "/api/workspaces", o, {"slug": f"-{tag}--x-", "name": "hyphens"}, node=2), 201,
         "slug with leading/trailing/double hyphens (regex allows them)")


# A9: creating an existing slug -> 409 for any user on any node; the existing workspace is unchanged
@rule("A9")
def a9(b):
    a, c = pool(2)
    ws = mkws(a)
    b.st(rq("POST", "/api/workspaces", c, {"slug": ws.slug, "name": "Other"}, node=1), 409, "same slug by another user on node1")
    b.st(rq("POST", "/api/workspaces", a, {"slug": ws.slug, "name": "Other 2"}, node=2), 409, "same slug by the owner on node2")
    its = [w for w in my_ws(a) if isinstance(w, dict) and w.get("slug") == ws.slug]
    b.ok(len(its) == 1 and its[0].get("name") == f"Chk {ws.slug}" and its[0].get("id") == ws.id,
         f"original workspace must be listed once, unchanged: {_short(its, 90)}")
    b.ok(ws_item(c, ws.slug) is None, "the 409 caller must not get the workspace in their list")


# A10: GET /api/workspaces -> 200 {workspaces} = exactly the caller's workspaces, each once, by id ascending; new user -> []
@rule("A10")
def a10(b):
    a, c = pool(2)
    t, _ = register("a10", node=2)
    w1, w2 = mkws(a), mkws(c, node=1)
    r = rq("GET", "/api/workspaces", t, node=1)
    if b.st(r, 200, "new user's list") and b.keys(r, {"workspaces"}, "new user's list"):
        b.eq(r.get("workspaces"), [], "a new user's workspaces")
    la = [w.get("slug") for w in my_ws(a) if isinstance(w, dict)]
    lc = [w.get("slug") for w in my_ws(c) if isinstance(w, dict)]
    b.ok(w1.slug in la and w2.slug not in la, "A's list must have A's workspace and not B's")
    b.ok(w2.slug in lc and w1.slug not in lc, "B's list must have B's workspace and not A's")
    join(c, w1.gen)
    r = rq("GET", "/api/workspaces", c, node=2)
    if b.st(r, 200, "list after join") and b.keys(r, {"workspaces"}, "list"):
        lst = [w for w in r.get("workspaces") or [] if isinstance(w, dict)]
        b.eq([w.get("slug") for w in lst].count(w1.slug), 1, "times the joined workspace is listed")
        ids = [w.get("id") for w in lst]
        b.ok(all(type(i) is int for i in ids) and ids == sorted(ids), f"workspaces must be ordered by id ascending: {ids[-6:]}")
        e = next((wsobj_err(w) for w in lst if wsobj_err(w)), None)
        b.ok(not e, f"list item: {e}")
    # any role counts, guest included: B demoted to guest in A's workspace still lists it (once)
    if avail("A21"):   # guests exist only with the role PATCH (A21)
        set_role(a, w1, c, "guest")
        lg = [w.get("slug") for w in my_ws(c, node=1) if isinstance(w, dict)]
        b.eq(lg.count(w1.slug), 1, "times the workspace is listed for a guest (GET /api/workspaces)")


# A11: GET members -> 200 {members:[{user_id, role, username, display_name, user}]}; one owner == owner_id; non-member 403
@rule("A11")
def a11(b):
    o, m1, m2, g, d = pool(5)
    ws = mkws(o)
    join(m1, ws.gen, node=1)
    join(m2, ws.gen, node=2)
    r = rq("GET", f"/api/workspaces/{ws.slug}/members", o)
    if b.st(r, 200, "GET members") and b.keys(r, {"members"}, "GET members"):
        lst = r.get("members") or []
        rs = {m.get("user_id"): m.get("role") for m in lst if isinstance(m, dict)}
        b.ok(len(lst) == 3 and rs == {o.id: "owner", m1.id: "member", m2.id: "member"},
             f"expected 3 entries owner/member/member, got {_short([(m.get('user_id'), m.get('role')) for m in lst], 90)}")
        e = next((member_err(m) for m in lst if member_err(m)), None)
        b.ok(not e, f"member entry: {e}")
        owners = [m.get("user_id") for m in lst if isinstance(m, dict) and m.get("role") == "owner"]
        b.ok(owners == [ws.w.get("owner_id")], f"exactly one owner equal to owner_id {ws.w.get('owner_id')}, got {owners}")
    join(g, ws.gen)
    if avail("A21"):   # guests exist only with the role PATCH (A21)
        set_role(o, ws, g, "guest")
        b.st(rq("GET", f"/api/workspaces/{ws.slug}/members", g, node=1), 200, "guest GET members")
    else:
        b.st(rq("GET", f"/api/workspaces/{ws.slug}/members", g, node=1), 200, "member GET members")
    b.st(rq("GET", f"/api/workspaces/{ws.slug}/members", d, node=2), 403, "non-member GET members")
    b.st(rq("GET", f"/api/workspaces/no-such-{secrets.token_hex(4)}/members", o), 404, "unknown slug")


# A12: one role per (workspace,user); exactly one owner == owner_id; joins/accepts never change or duplicate a membership
@rule("A12")
def a12(b):
    o, u, v, a, o2 = pool(5)
    ws = mkws(o)
    join(u, ws.gen, node=1)
    b.st(accept(v, invite(o, ws).get("code"), node=2), 200, "accept (setup)")
    join(a, ws.gen)
    set_role(o, ws, a, "admin")
    rs, _ = roles(o, ws)
    b.eq(rs, {o.id: "owner", u.id: "member", v.id: "member", a.id: "admin"}, "roles after create/join/accept/promote")
    c2 = mkchan(o, ws)
    for x in (o, a, u):
        b.st(rq("POST", f"/api/channels/{c2}/join", x, node=1), 200, "join public channel c2")
    rs, lst = roles(o, ws, node=2)
    b.ok(rs.get(o.id) == "owner" and rs.get(a.id) == "admin" and rs.get(u.id) == "member",
         f"joining c2 must not change roles: owner/admin/member -> {rs.get(o.id)}/{rs.get(a.id)}/{rs.get(u.id)}")
    ids = [m.get("user_id") for m in lst if isinstance(m, dict)]
    b.ok(len(ids) == len(set(ids)) == 4, f"each member must appear once (joined GEN and c2): {ids}")
    owners = [m.get("user_id") for m in lst if isinstance(m, dict) and m.get("role") == "owner"]
    it = ws_item(o, ws.slug)
    b.ok(owners == [o.id] and it is not None and it.get("owner_id") == o.id, f"exactly one owner == owner_id, got {owners}")
    ws2 = mkws(o2)
    join(o, ws2.gen)
    b.st(rq("PATCH", f"/api/workspaces/{ws2.slug}", o, {"name": "nope"}), 403, "owner of ws1 (member of ws2) PATCHes ws2")
    b.st(rq("PATCH", f"/api/workspaces/{ws2.slug}/members/{o.id}", o, {"role": "admin"}, node=1), 403,
         "owner of ws1 (member of ws2) changes a role in ws2")
    b.st(rq("POST", f"/api/workspaces/{ws2.slug}/channels", o, {"name": uniq_slug("p"), "is_private": True}, node=2), 403,
         "owner of ws1 (member of ws2) creates a private channel in ws2")
    rs2, _ = roles(o2, ws2)
    b.eq(rs2.get(o.id), "member", "role in ws2 of the ws1 owner")


# ================================================================ A: joining

# A13: POST /api/channels/{id}/join (no body) on a public channel -> 200 {channel}; idempotent, no duplicate; unknown id -> 404
@rule("A13", also=("B12",))
def a13(b):
    o, m = pool(2)
    ws = mkws(o)
    join(m, ws.gen, node=1)
    pub = mkchan(o, ws)
    r1 = rq("POST", f"/api/channels/{pub}/join", m, node=2)
    if b.st(r1, 200, "member joins PUB") and b.keys(r1, {"channel"}, "join"):
        b.eq(r1.get("channel", "id"), pub, "join channel.id")
    r2 = rq("POST", f"/api/channels/{pub}/join", m)
    if b.st(r2, 200, "member joins PUB again"):
        b.ok(r2.json == r1.json, f"second join must return the same body, got {_short(r2.json, 80)}")
    b.part("B12", lambda k: k.eq(chm(o, pub).count(m.id), 1, "times the member is in PUB's members after 2 joins"))
    for n in (0, 1):
        b.st(rq("POST", f"/api/channels/{ws.gen}/join", o, node=n), 200, "creator joins #general (already a member)")
    b.st(rq("POST", "/api/channels/99999999/join", m), 404, "unknown channel id")
    b.st(rq("POST", "/api/channels/abc/join", m, node=1), 404, "non-numeric channel id")


# A14: open workspace: a non-member joining a public channel -> 200, becomes a workspace "member", joins only that channel
@rule("A14", also=("B12",))
def a14(b):
    o, x, x2 = pool(3)
    ws = mkws(o)
    pub = mkchan(o, ws)
    r = rq("POST", f"/api/channels/{ws.gen}/join", x, node=1)
    b.st(r, 200, "outsider joins #general of an open workspace") and b.keys(r, {"channel"}, "join")
    rs, _ = roles(o, ws, node=2)
    b.eq(rs.get(x.id), "member", "role of the onboarded user")
    b.ok(ws_item(x, ws.slug) is not None, "the onboarded user's GET /api/workspaces does not list the workspace")
    b.st(rq("POST", f"/api/channels/{pub}/join", x2, node=2), 200, "outsider joins a public non-general channel")
    rs, _ = roles(o, ws)
    b.eq(rs.get(x2.id), "member", "role of the user onboarded via PUB")

    def members(k):
        k.ok(x2.id not in chm(o, ws.gen), "onboarding via PUB must not join #general")
        k.ok(x2.id in chm(o, pub), "the user onboarded via PUB is not in PUB's members")
    b.part("B12", members)


# A15: private channel join -> 200 only for an existing channel member; everyone else 403 (owner/admin too); no onboarding
@rule("A15", also=("B12",))
def a15(b):
    o, m, x, a = pool(4)
    ws = mkws(o)
    join(m, ws.gen)
    join(a, ws.gen, node=1)
    roles_on = avail("A21")   # admins exist only with the role PATCH (A21)
    if roles_on:
        set_role(o, ws, a, "admin")
    priv = mkchan(o, ws, private=True)
    b.st(rq("POST", f"/api/channels/{priv}/join", m, node=1), 403, "member (not in PRIV) joins PRIV")
    b.st(rq("POST", f"/api/channels/{priv}/join", a, node=2), 403, f"{'admin' if roles_on else 'second member'} (not in PRIV) joins PRIV")
    b.st(rq("POST", f"/api/channels/{priv}/join", o), 200, "creator re-joins PRIV")
    b.st(rq("POST", f"/api/channels/{priv}/join", x, node=1), 403, "outsider joins PRIV of an open workspace")
    rs, _ = roles(o, ws)
    b.ok(x.id not in rs, "outsider was onboarded by a rejected private join")
    if roles_on:
        priv_a = mkchan(a, ws, private=True)
        b.st(rq("POST", f"/api/channels/{priv_a}/join", o, node=2), 403, "workspace owner joins a private channel they are not in")

    def members(k):
        mem = chm(o, priv)
        k.ok(not ({m.id, a.id, x.id} & set(mem)), f"users rejected by a private join ended up in PRIV's members: {mem}")
    b.part("B12", members)


# A16: invite_only: a non-member's join -> 403 (public and #general too), not added; members still join; mode read per request
@rule("A16")
def a16(b):
    o, m, y, z = pool(4)
    ws = mkws(o)
    join(m, ws.gen, node=1)
    set_mode(o, ws, "invite_only")
    b.st(rq("POST", f"/api/channels/{ws.gen}/join", y, node=1), 403, "non-member joins #general of invite_only")
    pub = mkchan(o, ws)
    b.st(rq("POST", f"/api/channels/{pub}/join", y, node=2), 403, "non-member joins PUB of invite_only")
    rs, _ = roles(o, ws)
    b.ok(y.id not in rs, "rejected non-member was added to the workspace")
    b.ok(ws_item(y, ws.slug) is None, "rejected non-member lists the workspace")
    b.st(rq("POST", f"/api/channels/{pub}/join", m), 200, "existing member joins PUB of invite_only")
    set_mode(o, ws, "open", node=0)
    b.st(rq("POST", f"/api/channels/{ws.gen}/join", z, node=1), 200, "non-member joins on node1 after switching back to open")


# A17: a guest gets 403 joining any public channel (even one they are in), open or invite_only; back to member -> 200
@rule("A17", also=("B12",))
def a17(b):
    o, u = pool(2)
    ws = mkws(o)
    join(u, ws.gen, node=1)
    set_role(o, ws, u, "guest")
    pub = mkchan(o, ws)
    b.st(rq("POST", f"/api/channels/{pub}/join", u, node=1), 403, "guest joins PUB")
    b.st(rq("POST", f"/api/channels/{ws.gen}/join", u, node=2), 403, "guest joins #general (already in it)")
    rs, _ = roles(o, ws)
    b.eq(rs.get(u.id), "guest", "guest role after rejected joins")
    b.part("B12", lambda k: k.ok(u.id not in chm(o, pub), "a guest's rejected join put them in PUB's members"))
    set_mode(o, ws, "invite_only")
    b.st(rq("POST", f"/api/channels/{pub}/join", u), 403, "guest joins PUB of an invite_only workspace")
    set_role(o, ws, u, "member")
    b.st(rq("POST", f"/api/channels/{pub}/join", u, node=1), 200, "guest changed back to member joins PUB")


# A18: join order: 401 -> 404 -> 423 archived -> private (member 200 / else 403) -> non-member (invite_only 403 / onboard) -> guest 403
@rule("A18", also=("B14",))
def a18(b):
    o, g, x, m, o2 = pool(5)
    ws = mkws(o)
    join(g, ws.gen)
    set_role(o, ws, g, "guest")
    join(m, ws.gen, node=1)
    priv, arch = mkchan(o, ws, private=True), mkchan(o, ws)
    b.st(rq("POST", f"/api/channels/{ws.gen}/join", g), 403, "guest on #general (guest check before 'already a member')")
    ws2 = mkws(o2)
    set_mode(o2, ws2, "invite_only")
    b.st(rq("POST", f"/api/channels/{ws2.gen}/join", x, node=1), 403, "outsider on #general of invite_only")
    rs2, _ = roles(o2, ws2)
    b.ok(x.id not in rs2, "outsider added to the invite_only workspace")
    b.st(rq("POST", f"/api/channels/{priv}/join", x, node=2), 403, "outsider on PRIV of an open workspace")
    b.st(rq("POST", f"/api/channels/{priv}/join", o), 200, "PRIV member re-joins PRIV")

    def archived(k):  # needs archive (B13); join -> 423 is B14, checked before private/onboarding/guest (A18 order)
        need(rq("POST", f"/api/channels/{arch}/archive", o), 200, "archive channel", "channel")
        k.st(rq("POST", f"/api/channels/{arch}/join", m, node=1), 423, "join: member on an archived public channel")
        k.st(rq("POST", f"/api/channels/{arch}/join", g, node=2), 423, "join: guest on an archived public channel (423 before guest)")
        k.st(rq("POST", f"/api/channels/{arch}/join", x), 423, "join: outsider on an archived public channel (423 before onboarding)")
        need(rq("POST", f"/api/channels/{priv}/archive", o), 200, "archive private channel", "channel")
        k.st(rq("POST", f"/api/channels/{priv}/join", x, node=1), 423,
             "join: outsider on an archived private channel (423 before private)")
    b.part("B14", archived)
    rs, _ = roles(o, ws)
    b.ok(x.id not in rs, "outsider was onboarded by a rejected join")
    b.eq(rs.get(g.id), "guest", "guest role after rejected joins")


# A19: PATCH /api/workspaces/{slug} by owner/admin, any subset of {name, join_mode} -> 200 {workspace}; id/slug/owner_id fixed
@rule("A19")
def a19(b):
    o, a = pool(2)
    ws = mkws(o)
    join(a, ws.gen, node=1)
    set_role(o, ws, a, "admin")
    p = f"/api/workspaces/{ws.slug}"

    def patch(body, u=o, node=0, what=""):
        r = rq("PATCH", p, u, body, node=node)
        if b.st(r, 200, what or f"PATCH {body}") and b.keys(r, {"workspace"}, what or "PATCH"):
            e = wsobj_err(r.get("workspace"))
            if e:
                return b.err(f"PATCH response workspace: {e}")
            w = r.get("workspace")
            b.ok((w["id"], w["slug"], w["owner_id"]) == (ws.id, ws.slug, o.id),
                 f"PATCH must keep id/slug/owner_id {ws.id}/{ws.slug}/{o.id}, got {w['id']}/{w['slug']}/{w['owner_id']}")
            return w
        return None

    def listed(node, **exp):
        it = ws_item(o, ws.slug, node=node) or {}
        for k, v in exp.items():
            b.eq(it.get(k), v, f"GET /api/workspaces on node{node}: {k}")
    w = patch({"name": "Renamed A19"})
    if w:
        b.eq(w["name"], "Renamed A19", "PATCH name response")
    listed(1, name="Renamed A19")
    w = patch({"join_mode": "invite_only"}, node=1)
    if w:
        b.eq(w["join_mode"], "invite_only", "PATCH join_mode response")
    listed(2, join_mode="invite_only")
    patch({"join_mode": "open"}, node=2)
    listed(0, join_mode="open")
    w = patch({"name": "Both A19", "join_mode": "invite_only"})
    if w:
        b.ok((w["name"], w["join_mode"]) == ("Both A19", "invite_only"), f"PATCH with both fields: got {w['name']!r}/{w['join_mode']!r}")
    before = ws_item(o, ws.slug)
    w = patch({}, what="PATCH {}")
    if w and before:
        b.ok(all(w.get(k) == before.get(k) for k in WKEYS), f"PATCH {{}} changed the workspace: {_short(w, 80)}")
    patch({"slug": "other-" + secrets.token_hex(3), "owner_id": a.id, "id": BIG}, what="PATCH with slug/owner_id/id keys")
    w = patch({"name": "By admin"}, u=a, node=1, what="admin PATCHes the name")
    if w:
        b.eq(w["name"], "By admin", "admin PATCH name response")
    w = patch({"join_mode": "open"}, u=a, node=2, what="admin PATCHes join_mode")
    if w:
        b.eq(w["join_mode"], "open", "admin PATCH join_mode response")


# A20: PATCH workspace errors: 401 -> 404 slug -> 403 (member/guest/non-member) -> 400 (bad join_mode/name); nothing written
@rule("A20")
def a20(b):
    o, m, g, x = pool(4)
    ws = mkws(o)
    join(m, ws.gen, node=1)
    join(g, ws.gen, node=2)
    set_role(o, ws, g, "guest")
    p = f"/api/workspaces/{ws.slug}"
    for u, who in ((m, "member"), (g, "guest"), (x, "non-member")):
        b.st(rq("PATCH", p, u, {"name": "hack"}, node=1), 403, f"{who} PATCHes the name")
    b.st(rq("PATCH", p, m, {"join_mode": "closed"}), 403, "member PATCHes a bad join_mode (403 before 400)")
    b.st(rq("PATCH", p, o, {"join_mode": "closed", "name": "Z"}, node=2), 400, "owner PATCH bad join_mode + valid name")
    for i, jm in enumerate(("OPEN", "", None, 1)):
        b.st(rq("PATCH", p, o, {"join_mode": jm}, node=i % 3), 400, f"join_mode {jm!r}")
    for i, nm in enumerate(("", "   ", 123)):
        b.st(rq("PATCH", p, o, {"name": nm}, node=i % 3), 400, f"name {nm!r}")
    it = ws_item(o, ws.slug) or {}
    b.ok(it.get("name") == f"Chk {ws.slug}" and it.get("join_mode") == "open",
         f"rejected PATCHes must write nothing: name/join_mode now {it.get('name')!r}/{it.get('join_mode')!r}")
    nos = f"/api/workspaces/no-such-{secrets.token_hex(4)}"
    b.st(rq("PATCH", nos, o, {"name": "x"}), 404, "unknown slug")
    b.st(rq("PATCH", nos, x, {"join_mode": "bad"}, node=1), 404, "non-member + unknown slug (404 before 403)")


# ================================================================ A: roles

def member_resp_ok(b, r, uid, role, what):
    if b.st(r, 200, what) and b.keys(r, {"member"}, what):
        m = r.get("member")
        e = member_err(m)
        if e:
            return b.err(f"{what}: {e}")
        return b.ok(m["user_id"] == uid and m["role"] == role,
                    f"{what}: member must be {{user_id:{uid}, role:{role!r}}}, got {m['user_id']}/{m['role']!r}")
    return False


# A21: PATCH /members/{uid} {role: admin|member|guest} by owner (any non-owner) or admin (members/guests/self) -> 200 {member}
@rule("A21", also=("A23",))
def a21(b):
    o, u, a = pool(3)
    ws = mkws(o)
    join(u, ws.gen, node=1)
    join(a, ws.gen, node=2)
    set_role(o, ws, a, "admin")
    pu = f"/api/workspaces/{ws.slug}/members/{u.id}"
    for role in ("admin", "guest", "member", "guest", "admin", "member"):
        member_resp_ok(b, rq("PATCH", pu, o, {"role": role}), u.id, role, f"owner sets U to {role}")
        rs, _ = roles(o, ws, node=2)
        b.eq(rs.get(u.id), role, "GET members on node2 right after the PATCH on node0")
    member_resp_ok(b, rq("PATCH", pu, o, {"role": "member"}, node=1), u.id, "member", "repeated PATCH (same role)")
    for role in ("guest", "member", "admin"):
        member_resp_ok(b, rq("PATCH", pu, a, {"role": role}, node=1), u.id, role, f"admin sets U to {role}")
    member_resp_ok(b, rq("PATCH", f"/api/workspaces/{ws.slug}/members/{a.id}", a, {"role": "member"}, node=2), a.id, "member",
                   "admin sets self to member")
    b.part("A23", lambda k: k.st(rq("PATCH", pu, a, {"role": "guest"}), 403,
                                 "self-demoted admin (now member) PATCHes U (role read per request)"))


# A22: role missing/null/empty/non-string/other than admin|member|guest, or "owner" (any target) -> 400, nothing changes
@rule("A22")
def a22(b):
    o, u, a, g = pool(4)
    ws = team(o, admins=[a], members=[u], guests=[g])
    snap, _ = roles(o, ws)
    pu = f"/api/workspaces/{ws.slug}/members/{u.id}"
    for i, body in enumerate(({}, {"role": "superuser"}, {"role": ""}, {"role": None}, {"role": 1}, {"role": "Admin"},
                              {"role": "owner"})):
        b.st(rq("PATCH", pu, o, body, node=i % 3), 400, f"owner PATCH U {body}")
    for caller, target, who in ((o, a, "owner -> admin"), (a, u, "admin -> member"), (o, o, "owner -> self"),
                                (o, g, "owner -> guest")):
        b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{target.id}", caller, {"role": "owner"}, node=1), 400,
             f"{who} {{role:'owner'}}")
    rs, _ = roles(o, ws, node=2)
    b.eq(rs, snap, "roles after rejected PATCHes")
    it = ws_item(o, ws.slug) or {}
    b.eq(it.get("owner_id"), o.id, "owner_id after rejected PATCHes")


# A23: 403: caller member/guest/non-member (any target/value); target is the owner; admin targets another admin
@rule("A23")
def a23(b):
    o, a, q, u, g, n = pool(6)
    ws = team(o, admins=[a, q], members=[u], guests=[g])
    snap, _ = roles(o, ws)
    cases = ((u, u, "admin", "member sets self to admin"), (u, a, "member", "member sets admin to member"),
             (u, u, "owner", "member sends role 'owner' (403 before 400)"), (u, u, "bogus", "member sends a bogus role"),
             (u, o, "admin", "member targets the owner"), (g, g, "member", "guest sets self to member"),
             (n, u, "guest", "non-member sets a member to guest"), (a, q, "member", "admin sets another admin to member"),
             (a, o, "member", "admin sets the owner to member"), (o, o, "admin", "owner sets self to admin"),
             (o, o, "member", "owner sets self to member"), (o, o, "guest", "owner sets self to guest"))
    for i, (c, t, role, what) in enumerate(cases):
        b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{t.id}", c, {"role": role}, node=i % 3), 403, what)
    rs, _ = roles(o, ws, node=1)
    b.eq(rs, snap, "roles after the rejected PATCHes")
    it = ws_item(o, ws.slug) or {}
    b.eq(it.get("owner_id"), o.id, "owner_id after the rejected PATCHes")


# A24: unknown slug -> 404; owner/admin with a valid role on a user who is not a member (or unknown id) -> 404, no upsert
@rule("A24")
def a24(b):
    o, a, u, n = pool(4)
    ws = team(o, admins=[a], members=[u])
    b.st(rq("PATCH", f"/api/workspaces/no-such-ws-{secrets.token_hex(4)}/members/{u.id}", o, {"role": "admin"}), 404,
         "unknown slug")
    b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{n.id}", o, {"role": "admin"}, node=1), 404,
         "owner PATCHes a registered non-member")
    b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{n.id}", a, {"role": "member"}, node=2), 404,
         "admin PATCHes a registered non-member")
    b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{BIG}", o, {"role": "admin"}), 404, "unknown user id")
    b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/abc", o, {"role": "admin"}, node=1), 404, "non-numeric user id")
    rs, _ = roles(o, ws)
    b.ok(n.id not in rs, "a 404 role PATCH created a membership (no upsert)")


# A25: role PATCH order: 401 -> 404 slug -> 403 caller not owner/admin -> 400 role -> 404 target -> 403 owner -> 403 admin/admin -> 200
@rule("A25")
def a25(b):
    o, a1, a2, m, g, n = pool(6)
    ws = team(o, admins=[a1, a2], members=[m], guests=[g])
    snap, _ = roles(o, ws)
    role_of = {o.id: "owner", a1.id: "admin", a2.id: "admin", m.id: "member", g.id: "guest", n.id: None}

    def expected(c, t, v):
        cr, tr = role_of[c.id], role_of[t.id]
        if cr not in ("owner", "admin"):
            return 403
        if v not in ("admin", "member", "guest"):
            return 400
        if tr is None:
            return 404
        if tr == "owner":
            return 403
        if cr == "admin" and tr == "admin" and t is not c:
            return 403
        return 200
    cells = [(c, t, v, expected(c, t, v)) for c in (o, a1, m, g, n) for t in (o, a1, a2, m, g, n)
             for v in ("admin", "member", "guest", "owner", "bogus")]
    cells = [x for x in cells if x[3] != 200]  # 200 cells change state; A21 covers them

    def go(i):
        c, t, v, _ = cells[i]
        return rq("PATCH", f"/api/workspaces/{ws.slug}/members/{t.id}", c, {"role": v}, node=i % 3)
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(go, range(len(cells))))
    bad = []
    for (c, t, v, exp), r in zip(cells, res):
        if r.status != exp:
            tr = "self" if t is c else (role_of[t.id] or "non-member")
            bad.append(f"caller {role_of[c.id] or 'non-member'} -> target {tr} role {v!r}: expected {exp}, got {r.status}")
    if bad:
        b.err(f"{len(bad)} of {len(cells)} matrix cells wrong, e.g. {bad[0]} (PATCH /api/workspaces/{ws.slug}/members/<uid>)")
    nos = f"/api/workspaces/no-such-{secrets.token_hex(4)}/members/{m.id}"
    b.st(rq("PATCH", nos, m, {"role": "bogus"}), 404, "member + unknown slug + bad role (404 first)")
    b.st(rq("PATCH", nos, body={"role": "bogus"}, node=1), 401, "no token + unknown slug (401 first)")
    rs, _ = roles(o, ws, node=2)
    b.eq(rs, snap, "roles after the matrix (no cell may change anything)")


# A26: owner POST transfer_ownership {new_owner_id: admin} -> 200 {workspace, member}; target owner, previous owner admin
@rule("A26", also=("B5",))
def a26(b):
    o, a = pool(2)
    ws = team(o, admins=[a])
    r = rq("POST", f"/api/workspaces/{ws.slug}/transfer_ownership", o, {"new_owner_id": a.id})
    if not (b.st(r, 200, "transfer to an admin") and b.keys(r, {"workspace", "member"}, "transfer")):
        return
    e = wsobj_err(r.get("workspace"))
    b.ok(not e, f"transfer response workspace: {e}")
    b.eq(r.get("workspace", "owner_id"), a.id, "workspace.owner_id after transfer")
    b.eq(r.get("member", "role"), "owner", "member.role in the transfer response")
    b.eq(r.get("member", "user_id"), a.id, "member.user_id in the transfer response")
    for n in range(3):
        rs, lst = roles(o, ws, node=n)
        owners = [m.get("user_id") for m in lst if isinstance(m, dict) and m.get("role") == "owner"]
        b.ok(owners == [a.id] and rs.get(o.id) == "admin",
             f"node{n} members: owner must be only the new owner and the old owner admin, got owners {owners}, old {rs.get(o.id)!r}")

    def detail(k):  # B5 endpoint
        r = rq("GET", f"/api/workspaces/{ws.slug}", o, node=1)
        if k.st(r, 200, "detail after transfer_ownership"):
            k.eq(r.get("workspace", "owner_id"), a.id, "detail workspace.owner_id after transfer_ownership")
    b.part("B5", detail)
    for u, who in ((o, "previous owner"), (a, "new owner")):
        it = ws_item(u, ws.slug, node=2)
        b.ok(it is not None and it.get("owner_id") == a.id, f"{who}'s GET /api/workspaces must list it with the new owner_id")


# A27: transfer errors: 401 -> 404 slug -> 403 caller not owner -> 400 (missing/bad id, target not an admin, the owner itself)
@rule("A27")
def a27(b):
    o, p, q, u, g, n = pool(6)
    ws = team(o, admins=[p, q], members=[u], guests=[g])
    snap, _ = roles(o, ws)
    path = f"/api/workspaces/{ws.slug}/transfer_ownership"
    for i, (c, t, who) in enumerate(((p, q, "admin"), (u, p, "member"), (g, p, "guest"), (n, p, "non-member"))):
        b.st(rq("POST", path, c, {"new_owner_id": t.id}, node=i % 3), 403, f"{who} transfers")
    b.st(rq("POST", path, u, {}), 403, "member transfers with {} (403 before 400)")
    for i, (body, what) in enumerate((({"new_owner_id": u.id}, "to a member"), ({"new_owner_id": g.id}, "to a guest"),
                                      ({"new_owner_id": n.id}, "to a non-member"), ({"new_owner_id": BIG}, "to an unknown id"),
                                      ({"new_owner_id": o.id}, "to self"), ({}, "with {}"), ({"new_owner_id": None}, "null id"),
                                      ({"new_owner_id": "abc"}, "id 'abc'"), ({"new_owner_id": True}, "id true"))):
        b.st(rq("POST", path, o, body, node=i % 3), 400, f"owner transfers {what}")
    nos = f"/api/workspaces/no-such-ws-{secrets.token_hex(4)}/transfer_ownership"
    b.st(rq("POST", nos, o, {"new_owner_id": p.id}), 404, "unknown slug")
    b.st(rq("POST", nos, n, {"new_owner_id": p.id}, node=1), 404, "non-member + unknown slug (404 before 403)")
    rs, _ = roles(o, ws, node=2)
    b.eq(rs, snap, "roles after the rejected transfers")
    it = ws_item(o, ws.slug) or {}
    b.eq(it.get("owner_id"), o.id, "owner_id after the rejected transfers")


# A28: owner checks use the current role: after a transfer the old owner gets 403 on owner-only actions, the new owner 200
@rule("A28", also=("B13",))
def a28(b):
    o, a = pool(2)
    ws = team(o, admins=[a])
    c1 = mkchan(o, ws)
    need(rq("POST", f"/api/workspaces/{ws.slug}/transfer_ownership", o, {"new_owner_id": a.id}), 200, "transfer O -> A")
    tp = f"/api/workspaces/{ws.slug}/transfer_ownership"
    b.st(rq("POST", tp, o, {"new_owner_id": a.id}, node=1), 403, "previous owner transfers")
    b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{a.id}", o, {"role": "admin"}, node=2), 403,
         "previous owner PATCHes the new owner")

    def archive(k):  # B13 endpoint: archive/unarchive follow the CURRENT owner
        k.st(rq("POST", f"/api/channels/{c1}/archive", o), 403, "previous owner (now admin) archives a channel they created")
        k.st(rq("POST", f"/api/channels/{c1}/archive", a, node=1), 200, "new owner (after transfer_ownership) archives")
        k.st(rq("POST", f"/api/channels/{c1}/unarchive", o, node=2), 403, "previous owner (now admin) unarchives")
        k.st(rq("POST", f"/api/channels/{c1}/unarchive", a), 200, "new owner (after transfer_ownership) unarchives")
    b.part("B13", archive)
    for role in ("member", "admin"):
        b.st(rq("PATCH", f"/api/workspaces/{ws.slug}/members/{o.id}", a, {"role": role}, node=1), 200,
             f"new owner sets the previous owner to {role}")
    b.st(rq("POST", tp, a, {"new_owner_id": o.id}, node=2), 200, "new owner transfers back to an admin")
    rs, _ = roles(a, ws)
    b.ok(rs.get(o.id) == "owner" and rs.get(a.id) == "admin", f"roles after transfer back: {rs.get(o.id)!r}/{rs.get(a.id)!r}")
    it = ws_item(o, ws.slug) or {}
    b.eq(it.get("owner_id"), o.id, "owner_id after transfer back")


# A29: channel create: guest 403 (public and private); member public 201 / private 403; owner & admin 201 both; rejects create nothing
@rule("A29", also=("B12",))
def a29(b):
    o, a, m, g = pool(4)
    roles_on = avail("A21")   # admins and guests exist only with the role PATCH (A21)
    ws = team(o, admins=[a], members=[m], guests=[g]) if roles_on else team(o, members=[m])
    p = f"/api/workspaces/{ws.slug}/channels"
    gp, gv, mv = uniq_slug("g-pub"), uniq_slug("g-priv"), uniq_slug("m-priv")
    if roles_on:
        b.st(rq("POST", p, g, {"name": gp}), 403, "guest creates public")
        b.st(rq("POST", p, g, {"name": gv, "is_private": True}, node=1), 403, "guest creates private")
        b.st(rq("POST", p, o, {"name": gp}, node=2), 201, "owner creates the name a guest was refused")
    for body, what in (({"name": uniq_slug("m-pub")}, "member creates public (is_private omitted)"),
                       ({"name": uniq_slug("m-pub"), "is_private": False}, "member creates is_private false")):
        r = rq("POST", p, m, body, node=1)
        if b.st(r, 201, what):
            b.eq(r.get("channel", "is_private"), False, f"{what}: channel.is_private")
    b.st(rq("POST", p, m, {"name": mv, "is_private": True}), 403, "member creates private")
    for u, name, who in ((o, mv, "owner"), (o, uniq_slug("o-priv"), "owner")) + (((a, uniq_slug("a-priv"), "admin"),) if roles_on else ()):
        r = rq("POST", p, u, {"name": name, "is_private": True}, node=2)
        if b.st(r, 201, f"{who} creates private {name[:6]}"):
            b.eq(r.get("channel", "is_private"), True, f"{who} private channel.is_private")
            cid = r.get("channel", "id")
            b.part("B12", lambda k: k.ok(u.id in chm(u, cid), f"{who} (creator) is not in the new private channel's members"))
    if roles_on:
        set_role(o, ws, g, "member")
        b.st(rq("POST", p, g, {"name": uniq_slug("ex-guest")}, node=1), 201, "former guest (now member) creates public")


# A30: channel create order: 401 -> 404 slug -> 403 non-member -> 403 guest -> 403 member+private -> 400 -> 409 -> 201
@rule("A30", also=("B2", "B4"))
def a30(b):
    o, u, g, n = pool(4)
    ws = team(o, members=[u], guests=[g])
    p = f"/api/workspaces/{ws.slug}/channels"
    b.st(rq("POST", p, u, {"name": "Bad Name", "is_private": True}), 403, "member private + bad name (403 before 400)")
    b.st(rq("POST", p, g, {"name": "Bad Name"}, node=1), 403, "guest + bad name (403 before 400)")
    b.st(rq("POST", p, n, {"name": "Bad Name"}, node=2), 403, "non-member + bad name (403 before 400)")
    b.part("B2", lambda k: k.st(rq("POST", p, o, {"name": "Bad Name"}), 400, "owner creates 'Bad Name' (after the 403 checks)"))
    dup = uniq_slug("dup")
    b.st(rq("POST", p, o, {"name": dup}, node=1), 201, "owner creates a name")
    b.part("B4", lambda k: k.st(rq("POST", p, o, {"name": dup}, node=2), 409, "owner creates the same name again"))
    b.st(rq("POST", p, u, {"name": dup, "is_private": True}), 403, "member private duplicate (403 before 409)")
    b.part("B4", lambda k: k.st(rq("POST", p, u, {"name": dup}, node=1), 409, "member public duplicate (after the 403 checks)"))
    b.st(rq("POST", p, n, {"name": uniq_slug("n-pub")}, node=2), 403, "non-member of an open workspace creates (no onboarding)")
    rs, _ = roles(o, ws)
    b.ok(n.id not in rs, "channel create onboarded a non-member")
    b.st(rq("POST", f"/api/workspaces/no-such-{secrets.token_hex(4)}/channels", o, {"name": "x-y"}), 404, "unknown slug")


# ================================================================ A: invitations

# A31: owner/admin POST invitations (body optional) -> 201 {invitation}: code, workspace_id, max_uses 1, uses 0, expires_at null...
@rule("A31")
def a31(b):
    o, a = pool(2)
    ws = team(o, admins=[a])
    p = f"/api/workspaces/{ws.slug}/invitations"
    r = rq("POST", p, o, {})
    if b.st(r, 201, "owner creates {}") and b.keys(r, {"invitation"}, "create invitation"):
        i = r.get("invitation")
        e = inv_err(i)
        if e:
            b.err(e)
        else:
            exp = {"workspace_id": ws.id, "max_uses": 1, "uses": 0, "expires_at": None, "invited_user_id": None, "created_by": o.id}
            for k, v in exp.items():
                b.eq(i[k], v, f"default invitation {k}")
    r = rq("POST", p, o, {"max_uses": 3}, node=1)
    if b.st(r, 201, "create {max_uses:3}"):
        b.eq(r.get("invitation", "max_uses"), 3, "max_uses")
    r = rq("POST", p, o, {"expires_in_seconds": 3600}, node=2)
    if b.st(r, 201, "create {expires_in_seconds:3600}"):
        ca, ea = parse_ts(r.get("invitation", "created_at")), parse_ts(r.get("invitation", "expires_at"))
        d = (ea - ca).total_seconds() if ca and ea else None
        b.ok(d is not None and 3590 <= d <= 3610, f"expires_at - created_at must be ~3600 s, got {d} ({r.text[:80]})")
    r = rq("POST", p, a, {})
    if b.st(r, 201, "admin creates {}"):
        b.eq(r.get("invitation", "created_by"), a.id, "created_by of the admin's invitation")
    r = rq("POST", p, o, {"max_uses": None, "expires_in_seconds": None, "invited_user_id": None, "invited_username": None}, node=1)
    if b.st(r, 201, "create with every optional field null (= omitted)"):
        i = r.get("invitation") or {}
        b.ok((i.get("max_uses"), i.get("expires_at"), i.get("invited_user_id")) == (1, None, None),
             f"null fields must give the defaults 1/null/null, got {i.get('max_uses')!r}/{i.get('expires_at')!r}/{i.get('invited_user_id')!r}")
    b.st(rq("POST", p, o, node=2), 201, "create with no body at all")


# A32: {invited_user_id} or {invited_username} -> 201 with invited_user_id == T.id and max_uses 1 (a body max_uses is ignored)
@rule("A32")
def a32(b):
    o, t = pool(2)
    ws = mkws(o)
    p = f"/api/workspaces/{ws.slug}/invitations"
    for body, what in (({"invited_user_id": t.id}, "by id"), ({"invited_username": t.name}, "by username")):
        r = rq("POST", p, o, body, node=1)
        if b.st(r, 201, f"targeted invitation {what}"):
            b.eq(r.get("invitation", "invited_user_id"), t.id, f"invited_user_id ({what})")
            b.eq(r.get("invitation", "max_uses"), 1, f"max_uses ({what})")
    r = rq("POST", p, o, {"invited_user_id": t.id, "max_uses": 5}, node=2)
    if b.st(r, 201, "targeted invitation with max_uses 5"):
        b.eq(r.get("invitation", "max_uses"), 1, "max_uses of a targeted invitation sent with max_uses 5")
        code = r.get("invitation", "code")
        b.st(accept(t, code), 200, "target accepts")
        b.st(accept(t, code, node=1), 404, "target accepts the used (exhausted) code again")


# A33: max_uses not an int >= 1 / expires_in_seconds not an int / id+username of different users -> 400; unknown target -> 404
@rule("A33")
def a33(b):
    o, t1, t2, x = pool(4)
    ws = mkws(o)
    p = f"/api/workspaces/{ws.slug}/invitations"
    for i, body in enumerate(({"max_uses": 0}, {"max_uses": -1}, {"max_uses": "3"}, {"max_uses": 1.5}, {"max_uses": True},
                              {"expires_in_seconds": "abc"}, {"expires_in_seconds": True}, {"expires_in_seconds": 1.5},
                              {"invited_user_id": t1.id, "invited_username": t2.name})):
        b.st(rq("POST", p, o, body, node=i % 3), 400, f"create {body}")
    r = rq("POST", p, o, {"expires_in_seconds": 0})
    if b.st(r, 201, "create {expires_in_seconds:0} (already expired)"):
        code = r.get("invitation", "code")
        b.st(accept(x, code, node=1), 404, "accept an invitation created with expires_in_seconds 0")
        b.ok(code not in inv_list(o, ws), "an already-expired invitation is listed")
        rs, _ = roles(o, ws)
        b.ok(x.id not in rs, "a 404 accept added the user")
    b.st(rq("POST", p, o, {"expires_in_seconds": -5}, node=2), 201, "create {expires_in_seconds:-5} (any int)")
    b.st(rq("POST", p, o, {"invited_user_id": BIG}), 404, "unknown invited_user_id")
    b.st(rq("POST", p, o, {"invited_username": uniq("nouser")}, node=1), 404, "unknown invited_username")


# A34: create invitation order: 401 -> 404 slug -> 403 member/guest/non-member -> 400 body -> 404 unknown target -> 201
@rule("A34")
def a34(b):
    o, m, g, x = pool(4)
    ws = team(o, members=[m], guests=[g])
    p = f"/api/workspaces/{ws.slug}/invitations"
    for i, (u, who) in enumerate(((m, "member"), (g, "guest"), (x, "non-member"))):
        b.st(rq("POST", p, u, {}, node=i % 3), 403, f"{who} creates an invitation")
    b.st(rq("POST", p, m, {"max_uses": 0}), 403, "member with a bad body (403 before 400)")
    nos = f"/api/workspaces/no-such-ws-{secrets.token_hex(4)}/invitations"
    b.st(rq("POST", nos, o, {}, node=1), 404, "unknown slug")
    b.st(rq("POST", nos, x, {}, node=2), 404, "non-member + unknown slug (404 before 403)")
    b.st(rq("POST", p, o, {"max_uses": 0, "invited_user_id": BIG}), 400, "bad max_uses + unknown target (400 before 404)")


# A35: GET invitations (owner/admin) -> 200 {invitations}: exactly the active ones (not revoked/expired/used up); others 403
@rule("A35")
def a35(b):
    o, a, m, g, x, y = pool(6)
    ws = team(o, admins=[a], members=[m], guests=[g])
    ws2 = mkws(o, node=1)
    r = rq("GET", f"/api/workspaces/{ws2.slug}/invitations", o)
    if b.st(r, 200, "list with no invitations") and b.keys(r, {"invitations"}, "list invitations"):
        b.eq(r.get("invitations"), [], "invitations of a workspace without any")
    i1, i2, i3 = invite(o, ws).get("code"), invite(o, ws, {"max_uses": 3}).get("code"), invite(o, ws2).get("code")
    for u, who in ((o, "owner"), (a, "admin")):
        r = rq("GET", f"/api/workspaces/{ws.slug}/invitations", u, node=2)
        if b.st(r, 200, f"{who} lists") and b.keys(r, {"invitations"}, f"{who} lists"):
            codes = [i.get("code") for i in r.get("invitations") or [] if isinstance(i, dict)]
            b.ok(i1 in codes and i2 in codes and i3 not in codes,
                 f"{who}'s list must have both codes of this workspace and not the other workspace's: {codes}")
            e = next((inv_err(i) for i in r.get("invitations") or [] if inv_err(i)), None)
            b.ok(not e, f"list item: {e}")
    for i, (u, who) in enumerate(((m, "member"), (g, "guest"), (x, "non-member"))):
        b.st(rq("GET", f"/api/workspaces/{ws.slug}/invitations", u, node=i % 3), 403, f"{who} lists")
    b.st(rq("GET", f"/api/workspaces/no-such-{secrets.token_hex(4)}/invitations", o), 404, "unknown slug")
    i4 = invite(o, ws).get("code")
    need(accept(x, i4), 200, "accept default invitation")
    i5 = None
    if avail("A39"):   # revoke (not in the basics scope)
        i5 = invite(o, ws).get("code")
        need(rq("DELETE", f"/api/workspaces/{ws.slug}/invitations/{i5}", o), 200, "revoke")
    i6 = invite(o, ws, {"max_uses": 2}).get("code")
    need(accept(y, i6, node=1), 200, "accept max_uses 2 invitation once")
    lst = inv_list(o, ws, node=2)
    b.ok(i4 not in lst, "a used-up default invitation is still listed")
    if i5 is not None:
        b.ok(i5 not in lst, "a revoked invitation is still listed")
    b.ok(i6 in lst and lst[i6].get("uses") == 1 and lst[i6].get("max_uses") == 2,
         f"a max_uses 2 invitation used once must be listed with uses 1: {_short(lst.get(i6), 80)}")


# A36: POST /api/invitations/{code}/accept by a non-member -> 200 {workspace, member(role member)}; atomic uses+1; no channel joins
@rule("A36", also=("B12",))
def a36(b):
    o, x, x2, y, z = pool(5)
    ws = mkws(o)
    code = invite(o, ws).get("code")
    r = accept(x, code, node=1)
    if b.st(r, 200, "non-member accepts") and b.keys(r, {"workspace", "member"}, "accept"):
        b.eq(r.get("workspace", "slug"), ws.slug, "accept workspace.slug")
        e = wsobj_err(r.get("workspace"))
        b.ok(not e, f"accept response workspace: {e}")
        b.eq(r.get("member", "role"), "member", "accept member.role")
        b.eq(r.get("member", "user_id"), x.id, "accept member.user_id")
    rs, _ = roles(o, ws, node=2)
    b.eq(rs.get(x.id), "member", "role of the user who accepted")
    b.ok(ws_item(x, ws.slug) is not None, "accepter's GET /api/workspaces does not list the workspace")
    b.part("B12", lambda k: k.ok(x.id not in chm(o, ws.gen), "an invitation accept must not join #general"))
    c2 = invite(o, ws, {"max_uses": 2}).get("code")
    b.st(accept(x2, c2), 200, "first accept of a max_uses 2 invitation")
    lst = inv_list(o, ws)
    b.ok(c2 in lst and lst[c2].get("uses") == 1, f"after 1 of 2 uses the invitation must be listed with uses 1: {_short(lst.get(c2), 60)}")
    b.st(accept(y, c2, node=1), 200, "second accept of a max_uses 2 invitation")
    b.ok(c2 not in inv_list(o, ws), "a used-up invitation is still listed")
    set_mode(o, ws, "invite_only")
    b.st(accept(z, invite(o, ws).get("code"), node=2), 200, "accept into an invite_only workspace")
    rs, _ = roles(o, ws)
    b.ok(rs.get(y.id) == "member" and rs.get(z.id) == "member", "accepters must have role member")
    wc = mkws(o)
    cc = invite(o, wc, {"max_uses": 2}).get("code")
    res, bar = [None] * 3, threading.Barrier(3)

    def go(i, u):
        try:
            bar.wait(2)
        except threading.BrokenBarrierError:
            pass
        res[i] = accept(u, cc, node=i)
    ths = [threading.Thread(target=go, args=(i, u)) for i, u in enumerate((x, x2, y))]
    for t in ths:
        t.start()
    for t in ths:
        t.join(10)
    sts = sorted(r.status if r is not None else 0 for r in res)
    b.ok(sts == [200, 200, 404], f"3 concurrent accepts of a max_uses 2 code (nodes 0,1,2): expected [200, 200, 404], got {sts}")


# A37: unknown/revoked/expired/exhausted code -> 404 (nothing changes); targeted at someone else -> 403; order 404 -> 403 -> member
@rule("A37")
def a37(b):
    o, x, y, z, v, t = pool(6)
    ws = mkws(o)
    code = invite(o, ws).get("code")
    b.st(accept(x, code), 200, "first accept of a default invitation")
    b.st(accept(y, code, node=1), 404, "second user accepts a used-up default invitation")
    b.st(accept(x, code, node=2), 404, "the consumer re-accepts the exhausted code")
    b.st(accept(y, "nosuchcode" + secrets.token_hex(4)), 404, "unknown code")
    ws2 = mkws(o)
    c3 = invite(o, ws2, {"max_uses": 3}).get("code")
    for i, u in enumerate((x, y, z)):
        b.st(accept(u, c3, node=i), 200, f"accept {i + 1} of 3 (max_uses 3)")
    b.st(accept(v, c3), 404, "4th accept of a max_uses 3 invitation")
    cr = invite(o, ws).get("code")
    need(rq("DELETE", f"/api/workspaces/{ws.slug}/invitations/{cr}", o), 200, "revoke")
    b.st(accept(z, cr, node=1), 404, "accept a revoked code")
    ct = invite(o, ws, {"invited_user_id": t.id}).get("code")
    b.st(accept(y, ct, node=2), 403, "other user accepts an invited_user_id invitation")
    cu = invite(o, ws, {"invited_username": t.name}).get("code")
    b.st(accept(v, cu), 403, "other user accepts an invited_username invitation")
    ctr = invite(o, ws, {"invited_user_id": v.id}).get("code")
    need(rq("DELETE", f"/api/workspaces/{ws.slug}/invitations/{ctr}", o), 200, "revoke targeted")
    b.st(accept(y, ctr, node=1), 404, "other user accepts a revoked targeted code (404 before 403)")
    rs, _ = roles(o, ws)
    b.ok(not ({y.id, z.id, v.id} & set(rs)), "rejected accepters were added to the workspace")
    lst = inv_list(o, ws)
    b.ok(ct in lst and lst[ct].get("uses") == 0, "a 403 accept consumed a use of the targeted invitation")
    b.st(accept(t, ct, node=2), 200, "the target accepts after the 403")
    w4 = mkws(o)
    r = rq("POST", f"/api/workspaces/{w4.slug}/invitations", o, {"expires_in_seconds": 1, "max_uses": 5})
    if b.st(r, 201, "create {expires_in_seconds:1, max_uses:5}"):
        ce, t0 = r.get("invitation", "code"), time.monotonic()
        b.st(accept(x, ce, node=1), 200, "accept within 1 s of creation")

        def later(b):
            b.st(accept(y, ce, node=2), 404, "accept 1.6 s after creating a 1 s invitation")
            b.ok(ce not in inv_list(o, w4), "an expired invitation is still listed")
        b.later(later, due=t0 + 1.6)


# A38: an existing member accepting a valid code -> 200 same shape; role unchanged, uses unchanged, no duplicate row
@rule("A38")
def a38(b):
    o, m, g = pool(3)
    ws = team(o, members=[m], guests=[g])
    code = invite(o, ws, {"max_uses": 2}).get("code")
    for i, (u, role) in enumerate(((m, "member"), (o, "owner"), (g, "guest"))):
        r = accept(u, code, node=i)
        if b.st(r, 200, f"existing {role} accepts") and b.keys(r, {"workspace", "member"}, f"existing {role} accepts"):
            b.eq(r.get("member", "role"), role, f"member.role returned to an existing {role}")
        rs, lst = roles(o, ws, node=(i + 1) % 3)
        b.eq(rs.get(u.id), role, f"role of the existing {role} after accepting")
        ids = [x.get("user_id") for x in lst if isinstance(x, dict)]
        b.ok(len(ids) == len(set(ids)) == 3, f"accept by a member duplicated a membership: {ids}")
        lst_i = inv_list(o, ws)
        b.ok(code in lst_i and lst_i[code].get("uses") == 0, f"accept by an existing {role} consumed a use: {_short(lst_i.get(code), 60)}")


# A39: owner/admin DELETE invitations/{code} -> 200 {"deleted": true} (again too); unknown/other-workspace code -> 404; others 403
@rule("A39")
def a39(b):
    o, a, m, g, n, x = pool(6)
    ws = team(o, admins=[a], members=[m], guests=[g])
    ws2 = mkws(o, node=1)
    i1, i2, i3 = (invite(o, ws).get("code") for _ in range(3))
    j = invite(o, ws2).get("code")
    p = f"/api/workspaces/{ws.slug}/invitations"
    r = rq("DELETE", f"{p}/{i1}", o)
    if b.st(r, 200, "owner revokes"):
        b.eq(r.json, {"deleted": True}, "revoke body")
    b.ok(i1 not in inv_list(o, ws, node=1), "revoked code is still listed")
    b.st(accept(x, i1, node=2), 404, "accept a revoked code")
    r = rq("DELETE", f"{p}/{i2}", a, node=1)
    if b.st(r, 200, "admin revokes"):
        b.eq(r.json, {"deleted": True}, "admin revoke body")
    r = rq("DELETE", f"{p}/{i1}", o, node=2)
    if b.st(r, 200, "owner revokes the same code again"):
        b.eq(r.json, {"deleted": True}, "repeat revoke body")
    for i, (u, who) in enumerate(((m, "member"), (g, "guest"), (n, "non-member"))):
        b.st(rq("DELETE", f"{p}/{i3}", u, node=i % 3), 403, f"{who} revokes")
    b.st(rq("DELETE", f"{p}/nosuchcode{secrets.token_hex(3)}", m), 403, "member revokes an unknown code (403 before 404)")
    b.ok(i3 in inv_list(o, ws), "a 403 revoke removed the invitation")
    b.st(rq("DELETE", f"{p}/{j}", o, node=1), 404, "revoke another workspace's code via this slug")
    b.ok(j in inv_list(o, ws2), "a 404 revoke removed the other workspace's invitation")
    b.st(rq("DELETE", f"{p}/nosuchcode{secrets.token_hex(3)}", o, node=2), 404, "revoke an unknown code")
    b.st(rq("DELETE", f"/api/workspaces/no-such-{secrets.token_hex(4)}/invitations/{i3}", o), 404, "unknown slug")
    b.st(accept(x, i3, node=1), 200, "accept the code that survived the 403 revokes")


# A40: invite_only: non-member join -> 403; after accepting an invitation (200) the join of #general -> 200 {channel}; role member
@rule("A40", also=("B12",))
def a40(b):
    o, y = pool(2)
    ws = mkws(o)
    set_mode(o, ws, "invite_only")
    b.st(rq("POST", f"/api/channels/{ws.gen}/join", y, node=1), 403, "non-member joins #general of invite_only")
    b.st(accept(y, invite(o, ws).get("code"), node=2), 200, "accept an invitation")
    r = rq("POST", f"/api/channels/{ws.gen}/join", y)
    b.st(r, 200, "join #general after accepting") and b.keys(r, {"channel"}, "join")
    rs, _ = roles(o, ws, node=1)
    b.eq(rs.get(y.id), "member", "role after accept + join")
    b.part("B12", lambda k: k.ok(y.id in chm(o, ws.gen), "user is not in #general's members after accept + join"))


# ================================================================ main

def main():
    ensure_cluster(rep)
    # A1/A2 need no shared users: they run first so a broken register is reported with its own error body
    order = ["M0-1", "M0-2", "A1", "A2", *[f"R{i}" for i in range(1, 12)], "M0-3", *[f"A{i}" for i in range(3, 41)]]
    fns = dict(BLOCKS)
    for rid in order:
        extra = [x for x in ALSO.get(rid, ()) if rep.selected(x) and avail(x)]
        if not rep.want(rid) and not extra:
            continue
        if not rep.selected(rid):
            rep.cur = extra[0]   # block runs only for its part() assertions (e.g. --rules B12)
        b = Blk(rid)
        try:
            fns[rid](b)
        except PoolError:
            rep.cur = rid if rep.selected(rid) else extra[0]
            raise  # no users -> nothing else can run (lib prints FAIL <rid> + SKIP for the rest)
        except CheckError as e:
            b.err(str(e))
        except Exception as e:  # noqa: BLE001
            b.err(f"check crashed: {type(e).__name__}: {e} ({_lib._where(e.__traceback__)})")
        if not b.deferred:
            b.done()
    for due, b, fn in sorted(DEFER, key=lambda d: (d[0] is None, d[0] or 0)):
        rep.cur = b.rid
        left = (due or 0) - time.monotonic()
        if left > 0:
            time.sleep(left)
        try:
            fn(b)
        except CheckError as e:
            b.err(str(e))
        except Exception as e:  # noqa: BLE001
            b.err(f"check crashed: {type(e).__name__}: {e} ({_lib._where(e.__traceback__)})")
        b.done()
    if rep.want("M0-4"):  # the kill test: last, after the deferred aggregates
        b = Blk("M0-4")
        try:
            fns["M0-4"](b)
        except PoolError:
            rep.cur = "M0-4"
            raise
        except CheckError as e:
            b.err(str(e))
        except Exception as e:  # noqa: BLE001
            b.err(f"check crashed: {type(e).__name__}: {e} ({_lib._where(e.__traceback__)})")
        b.done()
    rep.finish()


if __name__ == "__main__":
    main()

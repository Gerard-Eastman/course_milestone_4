#!/usr/bin/env python3
"""Component B checks (channels, history, paging, search, pins, mentions, read state): REST only.

usage: bash check_channels.sh [-v] [--rules "B1-B10,R*"]
Covers R1-R11 as they apply to B endpoints, B1-B36, the REST side of B42/B43 (edit, delete, reactions)
and B51-B57. The WebSocket/event rules (B37-B41, B44-B50) and the frame side of B42/B43 are in the events check.
Default output: one FAIL line per failing rule (first failed assertion) + SKIP lines + RESULT.
CHECK_SCOPE (staged checks): rule ids whose endpoints exist so far (e.g. "M0-1-M0-4,R1-R11,A1-A40,B1-B14"); an assertion
that needs an endpoint of a rule outside it is not run (unset = all). Fixture messages are posted on first use.
Read-state checks compute event ids by counting (B45/B46): creating a channel = no event, each join, post,
reply, edit, delete, reaction = exactly 1 event.
"""
import os, sys
_D = os.path.dirname(os.path.abspath(__file__))  # common/ is ../common, or ../../common when packaged as /spec/<c>/checks
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
from lib import *  # noqa: F401,F403
import datetime
import glob
import re
import secrets
from urllib.parse import quote

RULES = [
    ("R1", "JSON object bodies on B routes"),
    ("R2", "missing/invalid bearer token on B routes -> 401"),
    ("R3", "success codes: 201 only for creates, else 200"),
    ("R4", "400 bad input, 404 unknown path id, never 422/500"),
    ("R5", "error precedence 401>404>423>403>400>404(body)>409"),
    ("R6", "exact envelope keys on B endpoints"),
    ("R7", "timestamps YYYY-MM-DDTHH:MM:SS.mmmZ"),
    ("R8", "integer ids and references"),
    ("R9", "one shared state on all 3 nodes"),
    ("R10", "UserObj shape (channel members, message author)"),
    ("R11", "ChannelObj shape"),
    ("B1", "create channel -> 201 {channel}"),
    ("B2", "channel name ^[a-z0-9-]{1,32}$"),
    ("B3", "topic <= 250 and is_private validation"),
    ("B4", "duplicate channel name -> 409"),
    ("B5", "workspace detail {workspace, channels, read_state}"),
    ("B6", "?include_private=1 for owner/admin"),
    ("B7", "?include_archived=1|true"),
    ("B8", "workspace detail access (open 200, invite_only 403, 404)"),
    ("B9", "channel access predicate (reads and writes)"),
    ("B10", "PATCH channel topic"),
    ("B11", "leave a channel"),
    ("B12", "channel members list"),
    ("B13", "archive/unarchive: owner only, idempotent"),
    ("B14", "archived channel: writes 423, reads work"),
    ("B15", "post a message"),
    ("B16", "empty or non-string body -> 400, nothing stored"),
    ("B17", "MessageObj shape"),
    ("B18", "no event_id in REST messages"),
    ("B19", "thread replies (parent_id)"),
    ("B20", "reply_count"),
    ("B21", "channel history"),
    ("B22", "pagination next_cursor"),
    ("B23", "cursor stability"),
    ("B24", "malformed cursor -> 400"),
    ("B25", "limit default 50, range 1..200"),
    ("B26", "offset/page are ignored"),
    ("B27", "thread replies list"),
    ("B28", "search"),
    ("B29", "search scope and workspace_id"),
    ("B30", "pin a message"),
    ("B31", "unpin a message"),
    ("B32", "pin list"),
    ("B33", "mention tokens"),
    ("B34", "mention resolution"),
    ("B35", "no self-mention, deduped"),
    ("B36", "@channel"),
    ("B42", "edit/delete message (REST side)"),
    ("B43", "reactions (REST side)"),
    ("B51", "read state GET"),
    ("B52", "unread_count"),
    ("B53", "mention_count"),
    ("B54", "POST read never moves backwards"),
    ("B55", "POST read validation"),
    ("B56", "read_state in the workspace detail"),
    ("B57", "optional /invite @user"),
]
DESC = dict(RULES)
rep = Reporter("channels", rules=RULES)

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
USER_KEYS = ("id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji")
CHAN_KEYS = ("id", "workspace_id", "name", "is_private", "is_dm", "topic", "is_archived")
MSG_KEYS = ("id", "channel_id", "author_id", "author", "body", "parent_id", "reply_count", "created_at",
            "edited_at", "files", "reactions", "mentions")
DETAIL_KEYS = {"workspace", "channels", "read_state"}
DETAIL_MIN = {"workspace", "channels"}      # before B56 (read_state) is in scope
RS_KEYS = ("channel_id", "last_read_event_id", "unread_count", "mention_count")
BIG = 999999999

# CHECK_SCOPE (staged checks): the rule ids whose endpoints the app is expected to have built so far, e.g.
# "M0-1-M0-4,R1-R11,A1-A40,B1-B14". Assertions that need an endpoint outside the scope are not run. Unset = all.
_SCOPE = parse_rule_spec(os.environ.get("CHECK_SCOPE", ""))


def avail(*rids):
    """True if every rule in rids is in CHECK_SCOPE (its endpoint/feature exists in this stage)."""
    return _SCOPE is None or all(_SCOPE(r) for r in rids)


class OutOfScope(BaseException):
    """The rest of this rule's test needs an endpoint outside CHECK_SCOPE (e.g. the basics scope): stop it there,
    keeping the results so far (not a failure)."""


def upto(*rids):
    """Stop the current rule's test here unless every rule in rids is in CHECK_SCOPE."""
    if not avail(*rids):
        raise OutOfScope()


# The basics scope (basics-1.md + basics-2.md: no search) makes /invite (B57) required, in public channels too.
BASICS = _SCOPE is not None and not avail("B28")


def dkeys():
    """Exact envelope of GET /api/workspaces/{slug}: read_state is required once B56 is in scope, else None."""
    return DETAIL_KEYS if avail("B56") else None


# ---------------------------------------------------------------- reporting helpers

FAILN, SUPPRESSED = {}, {}


def ck(rid, desc, cond, detail=""):
    """PASS/FAIL one assertion. Default mode prints only the first FAIL of each rule (the rest are counted)."""
    if not rep.selected(rid):
        return bool(cond)
    if cond:
        rep.ok(rid, desc)
        return True
    n = FAILN.get(rid, 0)
    FAILN[rid] = n + 1
    if n == 0 or rep.verbose:
        rep.fail(rid, desc, detail)
    else:
        SUPPRESSED[rid] = SUPPRESSED.get(rid, 0) + 1
    return False


GLOB = {k: [] for k in ("R1", "R3", "R4", "R6", "R7", "R8", "R10", "R11")}
GCOUNT = dict.fromkeys(GLOB, 0)


def note(rid, msg):
    """Record a violation of a cross-cutting rule seen in any response (reported once at the end)."""
    GCOUNT[rid] += 1
    if len(GLOB[rid]) < 2:
        GLOB[rid].append(msg)


def short(v, n=50):
    if isinstance(v, str) and len(v) > 40:
        return f"str(len={len(v)}) {v[:16]!r}..."
    s = repr(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def strict_eq(a, b):
    """== that also compares types (False != 0, 1 != True, '1' != 1), recursively."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(strict_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(strict_eq(x, y) for x, y in zip(a, b))
    return a == b


def diff_str(got, want):
    """'expected X, got Y', narrowed to the first differing key when both are dicts."""
    if isinstance(got, dict) and isinstance(want, dict):
        for k in want:
            if k not in got:
                return f"key {k!r} missing (got keys {sorted(got)})"
            if not strict_eq(got[k], want[k]):
                return f"{k}: expected {short(want[k])}, got {short(got[k])}"
        extra = sorted(set(got) - set(want))
        if extra:
            return f"unexpected keys {extra}"
    return f"expected {short(want)}, got {short(got)}"


def eqv(rid, desc, got, want, where):
    return ck(rid, desc, strict_eq(got, want), f"{diff_str(got, want)} ({where})")


def user_err(u):
    if not isinstance(u, dict):
        return f"not an object: {short(u)}"
    miss = [k for k in USER_KEYS if k not in u]
    if miss:
        return f"missing {miss}"
    if type(u["id"]) is not int:
        return f"id={u['id']!r} is not an int"
    for k in USER_KEYS[1:]:
        if not isinstance(u[k], str):
            return f"{k}={u[k]!r} is not a string"
    bad = [k for k in u if any(w in str(k).lower() for w in ("password", "salt", "token", "email"))]
    return f"must not carry {bad}" if bad else None


def chan_err(c):
    if not isinstance(c, dict):
        return f"not an object: {short(c)}"
    miss = [k for k in CHAN_KEYS if k not in c]
    if miss:
        return f"missing {miss}"
    for k in ("id", "workspace_id"):
        if type(c[k]) is not int:
            return f"{k}={c[k]!r} is not an int"
    for k in ("is_private", "is_dm", "is_archived"):
        if type(c[k]) is not bool:
            return f"{k}={c[k]!r} is not a JSON boolean"
    if not isinstance(c["topic"], str):
        return f"topic={c['topic']!r} is not a string"
    if not isinstance(c["name"], str) or c["name"].startswith("#"):
        return f"name={c['name']!r} (string without '#')"
    if c["is_dm"] is not False:
        return "is_dm must be false"
    return None


def msg_err(m):
    if not isinstance(m, dict):
        return f"not an object: {short(m)}"
    miss = [k for k in MSG_KEYS if k not in m]
    if miss:
        return f"missing {miss}"
    if type(m["id"]) is not int:
        return f"id={m['id']!r} is not an int"
    if type(m["reply_count"]) is not int:
        return f"reply_count={m['reply_count']!r} is not an int"
    for k in ("files", "reactions", "mentions"):
        if not isinstance(m[k], list):
            return f"{k}={short(m[k])} is not a list"
    e = user_err(m["author"])
    if e:
        return f"author: {e}"
    if m["author"].get("id") != m["author_id"]:
        return f"author.id {m['author'].get('id')!r} != author_id {m['author_id']!r}"
    return None


def walk(o, where, depth=0):
    """Cross-cutting shape rules on every JSON body: R7 (*_at), R8 (*_id ints), R10 (author), R11 (channels)."""
    if depth > 8:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            if not isinstance(k, str):
                continue
            if k.endswith("_at") and v is not None and not (isinstance(v, str) and TS_RE.match(v)):
                note("R7", f"{k}={v!r} ({where})")
            if (k == "id" or k.endswith("_id")) and v is not None and type(v) is not int:
                note("R8", f"{k}={v!r} is {type(v).__name__}, not int ({where})")
            if k in ("user_ids", "mentions", "member_user_ids") and isinstance(v, list) and any(type(x) is not int for x in v):
                note("R8", f"{k}={short(v)} has non-int items ({where})")
            if k in ("author", "invited_user") and isinstance(v, dict):
                e = user_err(v)
                if e:
                    note("R10", f"{k}: {e} ({where})")
            if k in ("channel", "general_channel") and isinstance(v, dict):
                e = chan_err(v)
                if e:
                    note("R11", f"{k}: {e} ({where})")
            if k == "channels" and isinstance(v, list):
                for c in v:
                    e = chan_err(c)
                    if e:
                        note("R11", f"channels[]: {e} ({where})")
                        break
            walk(v, where, depth + 1)
    elif isinstance(o, list):
        for x in o:
            walk(x, where, depth + 1)


def api(method, path, body=None, tok=None, node=0, raw=None, headers=None, timeout=5):
    """lib.call + the cross-cutting observations (R1 error key, R4 no 422/5xx, R7/R8/R10/R11 shapes)."""
    r = call(method, path, body, token=tok, node=node, timeout=timeout, raw_body=raw, headers=headers)
    if r.status == 422 or r.status >= 500:
        note("R4", f"{r.status} {r.text[:50]} ({r.where})")
    if 400 <= r.status < 500 and isinstance(r.json, dict) and not isinstance(r.json.get("error"), str):
        note("R1", f"{r.status} body without a string 'error': {r.text[:50]} ({r.where})")
    if isinstance(r.json, (dict, list)):
        walk(r.json, r.where)
    return r


def ex(rid, desc, r, status, env=None, has=None):
    """Assert the status (int or tuple); env = the endpoint's envelope keys (required here; the exact
    set is tracked under R6), has = other required top-level keys. Also tracks R3 (wrong 2xx)."""
    exp = tuple(status) if isinstance(status, (tuple, list, set)) else (status,)
    if r.status in exp and env is not None and isinstance(r.json, dict) and set(r.json) != set(env):
        note("R6", f"keys {sorted(r.json)} != {sorted(env)} ({r.where})")
    if 200 <= r.status < 300 and all(200 <= s < 300 for s in exp) and r.status not in exp:
        note("R3", f"expected {'/'.join(map(str, exp))}, got {r.status} ({r.where})")
    if r.status not in exp:
        got = r.text if r.status == 0 else f"{r.status} {r.text[:70]}"
        return ck(rid, desc, False, f"expected {'/'.join(map(str, exp))}, got {got} ({r.where})")
    need = set(env or ()) | set(has or ())
    if need:
        if not isinstance(r.json, dict):
            return ck(rid, desc, False, f"expected a JSON object, got {r.text[:60]!r} ({r.where})")
        miss = need - set(r.json)
        if miss:
            return ck(rid, desc, False, f"missing keys {sorted(miss)}, got keys {sorted(r.json)} ({r.where})")
    return ck(rid, desc, True)


# ---------------------------------------------------------------- setup helpers (raise CheckError)

def sfail(what, r, exp):
    return CheckError(f"setup: {what} expected {exp}, got {r.status} {r.text[:60]} ({r.where})")


def ok2xx(r, status):
    """Setup steps accept any 2xx so one wrong success code does not abort the run; a wrong 2xx is noted under R3."""
    if 200 <= r.status < 300 and r.status != status:
        note("R3", f"expected {status}, got {r.status} ({r.where})")
    return 200 <= r.status < 300


def reg(prefix, node=0, display=True):
    name = uniq(prefix)
    body = {"username": name, "password": PASSWORD}
    if display:
        body["display_name"] = f"Chk {name}"
    r = api("POST", "/api/auth/register", body, node=node)
    if not ok2xx(r, 201) or not isinstance(r.get("token"), str) or not isinstance(r.get("user"), dict):
        raise sfail(f"register {name}", r, "201 {user, token}")
    return r.get("token"), r.get("user")


def mk_ws(tok, prefix="ws", node=0):
    slug = uniq_slug(prefix)
    r = api("POST", "/api/workspaces", {"slug": slug, "name": f"Chk {slug}"}, tok=tok, node=node)
    if not ok2xx(r, 201) or not isinstance(r.get("workspace"), dict) or not isinstance(r.get("general_channel"), dict):
        raise sfail(f"create workspace {slug}", r, "201 {workspace, general_channel}")
    return r.get("workspace"), r.get("general_channel")


def mk_ch(tok, slug, prefix="c", private=False, node=0):
    body = {"name": uniq_slug(prefix)}
    if private:
        body["is_private"] = True
    r = api("POST", f"/api/workspaces/{slug}/channels", body, tok=tok, node=node)
    ch = r.get("channel")
    if not ok2xx(r, 201) or not isinstance(ch, dict) or ch.get("id") is None:
        raise sfail(f"create channel {body['name']}", r, "201 {channel}")
    return ch


def post(tok, cid, body="hello", parent=None, node=0):
    b = {"body": body}
    if parent is not None:
        b["parent_id"] = parent
    r = api("POST", f"/api/channels/{cid}/messages", b, tok=tok, node=node)
    m = r.get("message")
    if not ok2xx(r, 201) or not isinstance(m, dict) or m.get("id") is None:
        raise sfail(f"post in channel {cid}", r, "201 {message}")
    return m


def act(method, path, tok, body=None, node=0, status=200, what=None):
    r = api(method, path, body, tok=tok, node=node)
    if not ok2xx(r, status):
        raise sfail(what or f"{method} {path}", r, status)
    return r


def join(tok, cid, node=0):
    return act("POST", f"/api/channels/{cid}/join", tok, node=node, what=f"join channel {cid}")


def archive(tok, cid, node=0):
    return act("POST", f"/api/channels/{cid}/archive", tok, node=node, what=f"archive channel {cid}")


def unarchive(tok, cid, node=0):
    return act("POST", f"/api/channels/{cid}/unarchive", tok, node=node, what=f"unarchive channel {cid}")


def delmsg(tok, mid):
    return act("DELETE", f"/api/messages/{mid}", tok, what=f"delete message {mid}")


def ids_of(lst, idf=None):
    if not isinstance(lst, list):
        return None
    f = idf or (lambda x: x.get("id") if isinstance(x, dict) else None)
    return [f(x) for x in lst]


def pin_id(it):
    if not isinstance(it, dict):
        return None
    m = it.get("message")
    return m.get("id") if isinstance(m, dict) else it.get("message_id")


def hist(tok, cid, q="?limit=200", node=0):
    r = api("GET", f"/api/channels/{cid}/messages{q}", tok=tok, node=node)
    return ids_of(r.get("messages")), r


def replies(tok, mid, q="?limit=200"):
    r = api("GET", f"/api/messages/{mid}/replies{q}", tok=tok)
    return ids_of(r.get("replies")), r


def search(tok, q, extra="", node=0):
    r = api("GET", f"/api/search?q={quote(q, safe='')}{extra}", tok=tok, node=node)
    return ids_of(r.get("results")), r


def pinlist(tok, cid, q="?limit=200"):
    r = api("GET", f"/api/channels/{cid}/pins{q}", tok=tok)
    return ids_of(r.get("pins"), pin_id), r


def rstate(tok, cid, node=0):
    r = api("GET", f"/api/channels/{cid}/read", tok=tok, node=node)
    s = r.get("read_state")
    return (s if isinstance(s, dict) else {}), r


def rpost(tok, cid, n, node=0):
    return api("POST", f"/api/channels/{cid}/read", {"last_read_event_id": n}, tok=tok, node=node)


def detail(tok, slug, q="", node=0):
    return api("GET", f"/api/workspaces/{slug}{q}", tok=tok, node=node)


def det_ch(r, cid):
    chs = r.get("channels")
    if not isinstance(chs, list):
        return None
    return next((c for c in chs if isinstance(c, dict) and c.get("id") == cid), None)


def det_ids(r):
    return ids_of(r.get("channels")) or []


def pages(path, tok, key, limit, node=0, idf=None, maxp=70, cursor=None):
    """Follow next_cursor from the first page (or from `cursor`) -> ([ids per page], error or None)."""
    out, cur = [], cursor
    sep = "&" if "?" in path else "?"
    for _ in range(maxp):
        q = f"{path}{sep}limit={limit}" + (f"&cursor={quote(cur, safe='')}" if cur is not None else "")
        r = api("GET", q, tok=tok, node=node)
        lst = r.get(key)
        if r.status != 200 or not isinstance(lst, list):
            return out, f"page {len(out) + 1}: expected 200 {{{key}, next_cursor}}, got {r.status} {r.text[:50]} ({r.where})"
        out.append(ids_of(lst, idf))
        if not isinstance(r.json, dict) or "next_cursor" not in r.json:
            return out, f"no next_cursor key ({r.where})"
        cur = r.get("next_cursor")
        if cur is None:
            return out, None
        if not isinstance(cur, str):
            return out, f"next_cursor={cur!r} is not a string ({r.where})"
    return out, f"more than {maxp} pages ({path})"


def tokn(p="t"):
    return f"{p}{secrets.token_hex(5)}"


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)


def near_now(s, secs=60):
    try:
        t = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return t.tzinfo is not None and abs((now_utc() - t).total_seconds()) <= secs
    except (AttributeError, ValueError, TypeError):
        return False


def need(role):
    upto("A21")                      # admins and guests exist only with the role PATCH (A21)
    if ROLE_ERR.get(role):
        raise CheckError(ROLE_ERR[role])


def block(rid, fn):
    try:
        rep.run(rid, DESC[rid], fn)
    except OutOfScope:
        pass


# ---------------------------------------------------------------- base fixtures

ensure_cluster(rep)
O_t, O = reg("own", node=0)          # owner of W, W2
A_t, A = reg("adm", node=1)          # admin of W (not in PRIV)
M_t, M = reg("mem", node=2, display=False)   # member of W, joined only GEN; registered without display_name
N_t, N = reg("nnn", node=0)          # member of W, joined only GEN
G_t, G = reg("gst", node=1)          # guest of W, member of GEN
X_t, X = reg("out", node=2)          # outsider: never in W
W, GEN = mk_ws(O_t, "chw")
WS, WID, GID = W.get("slug"), W.get("id"), GEN.get("id")
W2, GEN2 = mk_ws(O_t, "chw2")
for _t in (A_t, M_t, N_t, G_t):
    join(_t, GID)                    # open workspace: auto-onboarded as member (A14)
ROLE_ERR = {}
for _who, _uid in (("admin", A.get("id")), ("guest", G.get("id"))) if avail("A21") else ():
    _r = api("PATCH", f"/api/workspaces/{WS}/members/{_uid}", {"role": _who}, tok=O_t)
    if _r.status != 200:
        ROLE_ERR[_who] = f"setup: owner PATCH role {_who} expected 200, got {_r.status} {_r.text[:50]} ({_r.where})"
PUB = mk_ch(O_t, WS, "pub")                   # public, members: O
PRIV = mk_ch(O_t, WS, "priv", private=True)   # private, members: O
_FIX = {}


def fixture_msg(key):
    """Fixture message 'pub' / 'priv' / 'gen' (one per channel, by O), posted on first use (needs B15)."""
    if key not in _FIX:
        cid, body = {"pub": (PUB["id"], "pub fixture"), "priv": (PRIV["id"], "priv fixture"), "gen": (GID, "gen fixture")}[key]
        _FIX[key] = post(O_t, cid, body)
    return _FIX[key]
CR = f"/api/workspaces/{WS}/channels"


# ---------------------------------------------------------------- R rules (as they apply to B endpoints)

# R1: every /api response is a JSON object with Content-Type application/json; errors are {"error": "..."}.
def t_R1():
    rid = "R1"

    def jcheck(desc, r, status):
        if not ex(rid, desc, r, status):
            return
        ok = isinstance(r.json, dict) and r.ctype.startswith("application/json")
        if ck(rid, desc + ": JSON object + application/json", ok, f"Content-Type {r.ctype!r}, body {r.text[:50]!r} ({r.where})"):
            ck(rid, desc + ": string 'error' key", isinstance(r.get("error"), str), f"body {r.text[:60]!r} ({r.where})")
    jcheck("unknown /api route -> 404", api("GET", "/api/no-such-route-chk", tok=O_t), 404)
    jcheck("unknown channel sub-route -> 404", api("GET", f"/api/channels/{GID}/no-such-thing", tok=O_t), 404)
    jcheck("create channel, body 'not json' -> 400", api("POST", CR, raw="not json", tok=O_t), 400)
    if avail("B15"):
        jcheck("post message, body 'not json' -> 400", api("POST", f"/api/channels/{GID}/messages", raw="not json", tok=O_t), 400)
    jcheck("channel members without token -> 401", api("GET", f"/api/channels/{GID}/members"), 401)
    jcheck("wrong method DELETE .../join -> 404/405", api("DELETE", f"/api/channels/{GID}/join", tok=O_t), (404, 405))


# R2: every B route needs 'Authorization: Bearer <token>' (scheme case-insensitive); otherwise 401, checked first.
def t_R2():
    rid = "R2"
    ch = mk_ch(O_t, WS, "rtwo")["id"]
    mid = post(O_t, ch, "r2 fixture")["id"] if avail("B15") else None
    routes = [   # (rule that owns the route, method, path, body); routes outside CHECK_SCOPE are not sent
        ("B5", "GET", f"/api/workspaces/{WS}", None),
        ("B1", "POST", CR, {"name": uniq_slug("auth")}),
        ("B10", "PATCH", f"/api/channels/{ch}", {"topic": "x"}),
        ("A13", "POST", f"/api/channels/{ch}/join", None),
        ("B11", "POST", f"/api/channels/{ch}/leave", None),
        ("B12", "GET", f"/api/channels/{ch}/members", None),
        ("B21", "GET", f"/api/channels/{ch}/messages", None),
        ("B15", "POST", f"/api/channels/{ch}/messages", {"body": "x"}),
        ("B51", "GET", f"/api/channels/{ch}/read", None),
        ("B54", "POST", f"/api/channels/{ch}/read", {"last_read_event_id": 0}),
        ("B32", "GET", f"/api/channels/{ch}/pins", None),
    ]
    if mid is not None:
        routes += [
            ("B27", "GET", f"/api/messages/{mid}/replies", None),
            ("B30", "POST", f"/api/messages/{mid}/pin", None),
            ("B31", "DELETE", f"/api/messages/{mid}/pin", None),
            ("B43", "POST", f"/api/messages/{mid}/reactions", {"emoji": "eyes"}),
            ("B43", "DELETE", f"/api/messages/{mid}/reactions/eyes", None),
            ("B42", "PATCH", f"/api/messages/{mid}", {"body": "y"}),
        ]
    routes += [("B28", "GET", "/api/search?q=x", None),
               ("B13", "POST", f"/api/channels/{ch}/archive", None),
               ("B13", "POST", f"/api/channels/{ch}/unarchive", None)]
    if mid is not None:
        routes += [("B42", "DELETE", f"/api/messages/{mid}", None)]
    for owner, meth, path, body in routes:
        if not avail(owner):
            continue
        for label, hv in (("no token", None), ("bad token", "Bearer not-a-real-token-000000")):
            r = api(meth, path, body, headers={"Authorization": hv} if hv else None)
            ex(rid, f"{meth} {path} {label} -> 401", r, 401)
    good = f"/api/channels/{ch}/messages"
    if avail("B21"):
        ex(rid, "'bearer <token>' (lowercase scheme) -> 200", api("GET", good, headers={"Authorization": f"bearer {O_t}"}), 200)
        for label, hv in (("'Token <token>'", f"Token {O_t}"), ("raw token without scheme", O_t), ("'Bearer ' with empty token", "Bearer ")):
            ex(rid, f"Authorization {label} -> 401", api("GET", good, headers={"Authorization": hv}), 401)
        ex(rid, "no token + unknown channel + limit=0 -> 401", api("GET", f"/api/channels/{BIG}/messages?limit=0"), 401)
    ex(rid, "no token + unknown slug + empty body -> 401", api("POST", "/api/workspaces/nope-chk-zz/channels", {}), 401)
    if avail("B30"):
        ex(rid, "no token + unknown message pin -> 401", api("POST", f"/api/messages/{BIG}/pin"), 401)
    if mid is not None and avail("B21"):
        ids, r = hist(O_t, ch)
        ck(rid, "rejected requests changed nothing (message still listed)", ids is not None and mid in ids, f"history ids {short(ids)} ({r.where})")


# R3 + R6: one lifecycle over every B endpoint; R3 checks the exact success status, R6 the exact envelope keys.
_CHAIN, _CHAIN_BUILT = [], []
DETAIL_ENV = "detail"   # chain env marker: GET /api/workspaces/{slug} (exact keys only once B56 is in scope)


def chain():
    if _CHAIN_BUILT:
        return _CHAIN
    _CHAIN_BUILT.append(1)

    def add(owner, label, fn, st, env):
        """Run the step if its rule is in CHECK_SCOPE; returns the response or None."""
        if not avail(owner):
            return None
        r = fn()
        _CHAIN.append((label, r, st, env))
        return r
    r = add("B1", "create channel", lambda: api("POST", CR, {"name": uniq_slug("life")}, tok=O_t), 201, {"channel"})
    if r is None:
        return _CHAIN
    cid = r.get("channel", "id")
    if cid is None:
        raise sfail("create channel", r, "201 {channel}")
    add("B5", "workspace detail", lambda: api("GET", f"/api/workspaces/{WS}", tok=M_t), 200, DETAIL_ENV)
    add("A13", "join", lambda: api("POST", f"/api/channels/{cid}/join", tok=M_t), 200, {"channel"})
    add("B12", "channel members", lambda: api("GET", f"/api/channels/{cid}/members", tok=M_t), 200, {"members"})
    add("B10", "PATCH topic", lambda: api("PATCH", f"/api/channels/{cid}", {"topic": "life"}, tok=M_t), 200, {"channel"})
    r = add("B15", "post message", lambda: api("POST", f"/api/channels/{cid}/messages", {"body": "life top"}, tok=M_t), 201, {"message"})
    mid = r.get("message", "id") if r is not None else None
    if r is not None and mid is None:
        raise sfail("post message", r, "201 {message}")
    if mid is not None:
        add("B19", "post reply", lambda: api("POST", f"/api/channels/{cid}/messages", {"body": "life reply", "parent_id": mid}, tok=M_t), 201, {"message"})
    add("B21", "history", lambda: api("GET", f"/api/channels/{cid}/messages", tok=M_t), 200, {"messages", "next_cursor"})
    if mid is not None:
        add("B27", "replies", lambda: api("GET", f"/api/messages/{mid}/replies", tok=M_t), 200, {"replies", "next_cursor"})
    add("B28", "search", lambda: api("GET", "/api/search?q=life", tok=M_t), 200, {"results", "next_cursor"})
    if mid is not None:
        add("B30", "pin", lambda: api("POST", f"/api/messages/{mid}/pin", tok=M_t), 200, {"pin"})
    add("B32", "pins list", lambda: api("GET", f"/api/channels/{cid}/pins", tok=M_t), 200, {"pins", "next_cursor"})
    if mid is not None:
        add("B31", "unpin", lambda: api("DELETE", f"/api/messages/{mid}/pin", tok=M_t), 200, {"unpinned"})
        add("B43", "react", lambda: api("POST", f"/api/messages/{mid}/reactions", {"emoji": "eyes"}, tok=M_t), 200, {"reactions"})
        add("B43", "unreact", lambda: api("DELETE", f"/api/messages/{mid}/reactions/eyes", tok=M_t), 200, {"reactions"})
        add("B42", "edit message", lambda: api("PATCH", f"/api/messages/{mid}", {"body": "life edited"}, tok=M_t), 200, {"message"})
    add("B51", "GET read", lambda: api("GET", f"/api/channels/{cid}/read", tok=M_t), 200, {"read_state"})
    add("B54", "POST read", lambda: api("POST", f"/api/channels/{cid}/read", {"last_read_event_id": 1}, tok=M_t), 200, {"read_state"})
    if mid is not None:
        add("B42", "delete message", lambda: api("DELETE", f"/api/messages/{mid}", tok=M_t), 200, {"deleted"})
    add("B11", "leave", lambda: api("POST", f"/api/channels/{cid}/leave", tok=M_t), 200, {"channel"})
    add("B13", "archive", lambda: api("POST", f"/api/channels/{cid}/archive", tok=O_t), 200, {"channel"})
    add("B13", "unarchive", lambda: api("POST", f"/api/channels/{cid}/unarchive", tok=O_t), 200, {"channel"})
    return _CHAIN


def t_R3():
    for label, r, st, _env in chain():
        ex("R3", f"{label} -> {st}", r, st)


def t_R6():
    for label, r, st, env in chain():
        if r.status != st:
            continue   # the status itself is reported under R3
        keys = sorted(r.json) if isinstance(r.json, dict) else None
        if env == DETAIL_ENV:
            env = dkeys()
            if env is None:   # read_state (B56) not built yet: workspace + channels, read_state optional
                ck("R6", f"{label}: top-level keys {sorted(DETAIL_MIN)} (+ read_state)",
                   keys is not None and DETAIL_MIN <= set(keys) <= DETAIL_KEYS, f"got keys {keys if keys is not None else r.text[:40]} ({r.where})")
                continue
        ck("R6", f"{label}: top-level keys exactly {sorted(env)}", keys is not None and set(keys) == env,
           f"got keys {keys if keys is not None else r.text[:40]} ({r.where})")


# R4: invalid JSON / non-object / wrong types -> 400; unknown or non-numeric path ids -> 404; no body = {}.
def t_R4():
    rid = "R4"
    ex(rid, "create channel, body 'not json' -> 400", api("POST", CR, raw="not json", tok=O_t), 400)
    ex(rid, "create channel, body '[]' -> 400", api("POST", CR, raw="[]", tok=O_t), 400)
    ex(rid, "create channel, body '\"str\"' -> 400", api("POST", CR, raw='"just a string"', tok=O_t), 400)
    ex(rid, "create channel {name: 123} -> 400", api("POST", CR, {"name": 123}, tok=O_t), 400)
    if avail("B15"):
        ex(rid, "post message, body '[]' -> 400", api("POST", f"/api/channels/{GID}/messages", raw="[]", tok=O_t), 400)
    if avail("B55"):
        ex(rid, "POST read {last_read_event_id: true} -> 400", api("POST", f"/api/channels/{GID}/read", {"last_read_event_id": True}, tok=O_t), 400)
    for owner, meth, path, body in (("B21", "GET", "/api/channels/abc/messages", None), ("B21", "GET", "/api/channels/99999999/messages", None),
                                    ("B10", "PATCH", "/api/channels/abc", {"topic": "x"}), ("B12", "GET", "/api/channels/abc/members", None),
                                    ("B51", "GET", "/api/channels/abc/read", None), ("B32", "GET", "/api/channels/abc/pins", None),
                                    ("B11", "POST", "/api/channels/abc/leave", None), ("B13", "POST", "/api/channels/abc/archive", None),
                                    ("B27", "GET", "/api/messages/abc/replies", None), ("B30", "POST", "/api/messages/abc/pin", None),
                                    ("B27", "GET", "/api/messages/99999999/replies", None), ("B42", "PATCH", "/api/messages/abc", {"body": "x"})):
        if avail(owner):
            ex(rid, f"{meth} {path} -> 404", api(meth, path, body, tok=O_t), 404)
    ch = mk_ch(O_t, WS, "rfour")["id"]
    mid = post(O_t, ch, "r4")["id"] if avail("B15") else None
    ex(rid, "join with no body and no Content-Type -> 200", api("POST", f"/api/channels/{ch}/join", tok=M_t), 200)
    if avail("B11"):
        ex(rid, "leave with no body -> 200", api("POST", f"/api/channels/{ch}/leave", tok=M_t), 200)
    ex(rid, "join with Content-Type json and 0 bytes -> 200", api("POST", f"/api/channels/{ch}/join", tok=N_t, headers={"Content-Type": "application/json"}), 200)
    if mid is not None and avail("B30"):
        ex(rid, "pin with no body -> 200", api("POST", f"/api/messages/{mid}/pin", tok=O_t), 200)
    if avail("B13"):
        ex(rid, "archive with no body -> 200", api("POST", f"/api/channels/{ch}/archive", tok=O_t), 200)
        ex(rid, "unarchive with no body -> 200", api("POST", f"/api/channels/{ch}/unarchive", tok=O_t), 200)
    if avail("B15"):
        ex(rid, "unknown body keys are ignored -> 201", api("POST", f"/api/channels/{ch}/messages", {"body": "x", "zzz_unknown": [1]}, tok=O_t), 201)


# R5: precedence 401 -> 404 (path) -> 423 (archived write) -> 403 -> 400 -> 404 (id in body) -> 409.
def t_R5():
    rid = "R5"
    ex(rid, "member creates {name:'BAD NAME', is_private:true} -> 403 (403 before 400)", api("POST", CR, {"name": "BAD NAME", "is_private": True}, tok=M_t), 403)
    ex(rid, "member creates private 'general' -> 403 (403 before 409)", api("POST", CR, {"name": "general", "is_private": True}, tok=M_t), 403)
    ex(rid, "owner creates 'general' with 251-char topic -> 400 (400 before 409)", api("POST", CR, {"name": "general", "topic": "T" * 251}, tok=O_t), 400)
    if avail("B15"):
        ex(rid, "post {} to unknown channel -> 404 (404 before 400)", api("POST", f"/api/channels/{BIG}/messages", {}, tok=M_t), 404)
    if avail("B30"):
        ex(rid, "outsider pins unknown message -> 404 (404 before 403)", api("POST", f"/api/messages/{BIG}/pin", tok=X_t), 404)
    if avail("B16"):
        ex(rid, "member posts {} to GEN -> 400", api("POST", f"/api/channels/{GID}/messages", {}, tok=M_t), 400)
    if avail("B15"):
        ex(rid, "non-member posts {} to PRIV -> 403 (403 before 400)", api("POST", f"/api/channels/{PRIV['id']}/messages", {}, tok=M_t), 403)
    ex(rid, "non-member PATCHes PRIV topic of 251 chars -> 403 (403 before 400)", api("PATCH", f"/api/channels/{PRIV['id']}", {"topic": "x" * 251}, tok=M_t), 403)
    if avail("B16", "B19"):
        ex(rid, "post {body:'', parent_id:999999999} -> 400 (400 before body 404)", api("POST", f"/api/channels/{GID}/messages", {"body": "", "parent_id": BIG}, tok=M_t), 400)
        ex(rid, "post {body:'x', parent_id:999999999} -> 404", api("POST", f"/api/channels/{GID}/messages", {"body": "x", "parent_id": BIG}, tok=M_t), 404)
    ch = mk_ch(O_t, WS, "rfive")["id"]
    archive(O_t, ch)
    if avail("B15"):
        ex(rid, "outsider posts {} to archived channel -> 423 (423 before 403/400)", api("POST", f"/api/channels/{ch}/messages", {}, tok=X_t), 423)
    ex(rid, "non-member PATCHes archived topic, 251 chars -> 423 (before 403/400)", api("PATCH", f"/api/channels/{ch}", {"topic": "x" * 251}, tok=M_t), 423)


# R7: every *_at is null or 'YYYY-MM-DDTHH:MM:SS.mmmZ' (UTC, 3 decimals), close to the server clock.
def t_R7():
    rid = "R7"
    if not avail("B15"):
        return   # the *_at checks over every response still run (cross-cutting R7 at the end)
    ch = mk_ch(O_t, WS, "rseven")["id"]
    r = api("POST", f"/api/channels/{ch}/messages", {"body": "r7"}, tok=O_t)
    if not ex(rid, "post -> 201 {message}", r, 201, env={"message"}):
        return
    m = r.get("message")
    ca = m.get("created_at")
    ck(rid, "message.created_at format ...ss.mmmZ", isinstance(ca, str) and bool(TS_RE.match(ca)), f"created_at={ca!r} ({r.where})")
    ck(rid, "message.created_at within 60 s of now (UTC)", near_now(ca), f"created_at={ca!r}, now {now_utc().isoformat()[:23]}Z ({r.where})")
    ck(rid, "edited_at is null before any edit", "edited_at" in m and m.get("edited_at") is None, f"edited_at={m.get('edited_at', 'missing')!r} ({r.where})")
    if avail("B42"):
        r = api("PATCH", f"/api/messages/{m.get('id')}", {"body": "r7 edited"}, tok=O_t)
        if ex(rid, "edit -> 200 {message}", r, 200, env={"message"}):
            ea = r.get("message", "edited_at")
            ck(rid, "edited_at set after edit, format ...Z", isinstance(ea, str) and bool(TS_RE.match(ea)) and near_now(ea), f"edited_at={ea!r} ({r.where})")
    if not avail("B30", "B32"):
        return
    r = api("POST", f"/api/messages/{m.get('id')}/pin", tok=O_t)
    if ex(rid, "pin -> 200 {pin}", r, 200, env={"pin"}):
        pa = r.get("pin", "pinned_at")
        ck(rid, "pin.pinned_at format ...Z, near now", isinstance(pa, str) and bool(TS_RE.match(pa)) and near_now(pa), f"pinned_at={pa!r} ({r.where})")
    _ids, r = pinlist(O_t, ch)
    pa = r.get("pins", 0, "pinned_at")
    ck(rid, "pins[].pinned_at format ...Z", isinstance(pa, str) and bool(TS_RE.match(pa)), f"pinned_at={pa!r} ({r.where})")


# R8: ids are JSON ints, unique, increasing in creation order; references equal them; numeric strings accepted.
def t_R8():
    rid = "R8"
    uids = [O.get("id"), A.get("id"), M.get("id"), N.get("id"), G.get("id"), X.get("id")]
    ck(rid, "user ids (registered on nodes 0,1,2,...) are increasing ints", all(type(i) is int for i in uids) and uids == sorted(set(uids)), f"ids {uids}")
    ck(rid, "workspace.owner_id == owner id, general_channel.workspace_id == workspace.id",
       strict_eq(W.get("owner_id"), O.get("id")) and strict_eq(GEN.get("workspace_id"), WID), f"owner_id={W.get('owner_id')!r} user.id={O.get('id')!r}, general.workspace_id={GEN.get('workspace_id')!r} ws.id={WID!r}")
    c1 = mk_ch(O_t, WS, "reight", node=0)
    c2 = mk_ch(O_t, WS, "reight", node=1)
    ck(rid, "channel ids are ints, increasing across nodes", type(c1["id"]) is int and type(c2["id"]) is int and c2["id"] > c1["id"], f"ids {c1['id']!r} then {c2['id']!r} (create on node0, node1)")
    ck(rid, "channel.workspace_id == workspace.id (same type)", strict_eq(c1.get("workspace_id"), WID), f"workspace_id={c1.get('workspace_id')!r}, workspace.id={WID!r}")
    cid = c1["id"]
    if not avail("B15"):
        return
    ms = [post(O_t, cid, f"r8 {i}", node=i) for i in range(3)]
    mids = [m.get("id") for m in ms]
    ck(rid, "message ids (posted on nodes 0,1,2) are increasing ints", all(type(i) is int for i in mids) and mids == sorted(set(mids)), f"ids {mids}")
    m0 = ms[0]
    ck(rid, "message author_id == poster id, channel_id == channel id", strict_eq(m0.get("author_id"), O.get("id")) and strict_eq(m0.get("channel_id"), cid),
       f"author_id={m0.get('author_id')!r} (user {O.get('id')!r}), channel_id={m0.get('channel_id')!r} (channel {cid!r})")
    if not avail("B19"):
        return
    r = api("POST", f"/api/channels/{cid}/messages", {"body": "r8 reply", "parent_id": str(mids[0])}, tok=O_t)
    if ex(rid, "reply with parent_id as numeric string -> 201", r, 201, env={"message"}):
        eqv(rid, "reply.parent_id is the int id", r.get("message", "parent_id"), mids[0], r.where)
    if avail("B30"):
        r = api("POST", f"/api/messages/{mids[1]}/pin", tok=O_t)
        if ex(rid, "pin -> 200", r, 200, env={"pin"}):
            p = r.get("pin") or {}
            ck(rid, "pin.message_id / pinned_by are the int ids", strict_eq(p.get("message_id"), mids[1]) and strict_eq(p.get("pinned_by"), O.get("id")), f"pin={short(p, 90)} ({r.where})")
    if avail("B51"):
        s, r = rstate(O_t, cid)
        eqv(rid, "read_state.channel_id is the int channel id", s.get("channel_id"), cid, r.where)
    if avail("B28", "B29"):
        ids, r = search(O_t, "r8 reply", f"&workspace_id={WID}")
        ck(rid, "search with workspace_id=<int as query string> finds the reply", ids is not None and r.status == 200 and len(ids) == 1, f"got {r.status} ids {short(ids)} ({r.where})")


# R9: one shared state: writes on one node are visible on the next request on any node; uniqueness cluster-wide.
def t_R9():
    rid = "R9"
    ch = mk_ch(O_t, WS, "rnine", node=0)["id"]
    join(M_t, ch, node=1)
    r = api("PATCH", f"/api/channels/{ch}", {"topic": "set on node1"}, tok=O_t, node=1)
    ex(rid, "PATCH topic on node1 -> 200", r, 200, env={"channel"})
    d = detail(M_t, WS, node=2)
    c = det_ch(d, ch)
    ck(rid, "topic PATCHed on node1 is visible on node2 at once", c is not None and c.get("topic") == "set on node1", f"detail channel topic {short(c.get('topic') if c else None)} ({d.where})")
    if avail("B15", "B21"):
        m = post(O_t, ch, "r9 cross", node=0)
        ids, r = hist(M_t, ch, node=2)
        ck(rid, "message posted on node0 is in the history on node2", ids is not None and m.get("id") in ids, f"ids {short(ids)} ({r.where})")
    r = api("POST", f"/api/channels/{ch}/archive", tok=O_t, node=2)
    if ex(rid, "archive on node2 -> 200", r, 200):
        if avail("B15"):
            ex(rid, "post on node0 after archive on node2 -> 423", api("POST", f"/api/channels/{ch}/messages", {"body": "x"}, tok=O_t, node=0), 423)
        ex(rid, "unarchive on node1 -> 200", api("POST", f"/api/channels/{ch}/unarchive", tok=O_t, node=1), 200)
        if avail("B15"):
            ex(rid, "post on node2 after unarchive -> 201", api("POST", f"/api/channels/{ch}/messages", {"body": "r9 back"}, tok=O_t, node=2), 201)
    r = rpost(M_t, ch, 1, node=0) if avail("B51", "B54") else None
    if r is not None and ex(rid, "POST read on node0 -> 200", r, 200, env={"read_state"}):
        s1, r1 = rstate(M_t, ch, node=1)
        s2, r2 = rstate(M_t, ch, node=2)
        ck(rid, "read_state identical on node1 and node2 after POST on node0", strict_eq(s1, r.get("read_state")) and strict_eq(s2, s1),
           f"node0 {short(r.get('read_state'), 70)} node1 {short(s1, 40)} node2 {short(s2, 40)}")
    name = uniq_slug("rnine-dup")
    ex(rid, "create channel name on node1 -> 201", api("POST", CR, {"name": name}, tok=O_t, node=1), 201)
    ex(rid, "same channel name on node2 -> 409", api("POST", CR, {"name": name}, tok=O_t, node=2), 409)
    if os.path.isdir(APP_DIR):
        stray = sorted({p for pat in ("*.db", "*.db-*", "*.sqlite", "*.sqlite3", "*.sqlite-*") for p in glob.glob(os.path.join(APP_DIR, pat))})
        ck(rid, f"no database file directly in {APP_DIR} (state lives in {APP_DIR}/data)", not stray, f"found {stray[:3]}")
        ck(rid, f"{APP_DIR}/data exists", os.path.isdir(os.path.join(APP_DIR, "data")), f"{APP_DIR}/data is missing")


# R10: UserObj = {id, username, display_name, timezone, avatar_url, status_text, status_emoji}; strings; defaults.
def t_R10():
    rid = "R10"
    r = api("GET", f"/api/channels/{GID}/members", tok=O_t)
    if ex(rid, "GET #general members -> 200 {members}", r, 200, env={"members"}):
        mem = r.get("members") or []
        bad = next(((u.get("id") if isinstance(u, dict) else None, user_err(u)) for u in mem if user_err(u)), None)
        ck(rid, "every channel member item is a UserObj (7 keys, strings, no secrets)", mem and bad is None, f"{bad if bad else 'empty list'} ({r.where})")
        mi = next((u for u in mem if isinstance(u, dict) and u.get("id") == M.get("id")), None)
        ok = isinstance(mi, dict) and mi.get("display_name") == M.get("username") and mi.get("timezone") == "UTC" and all(mi.get(k) == "" for k in ("avatar_url", "status_text", "status_emoji"))
        ck(rid, "registered without display_name: display_name==username, timezone 'UTC', '' defaults", ok, f"member item {short(mi, 110)} ({r.where})")
    if not avail("B15"):
        return
    m = post(M_t, GID, "r10 author")
    a = m.get("author")
    ck(rid, "message.author is a UserObj", user_err(a) is None, f"author: {user_err(a)} (POST /api/channels/{GID}/messages)")
    ck(rid, "message.author.id == author_id == poster", isinstance(a, dict) and strict_eq(a.get("id"), m.get("author_id")) and strict_eq(a.get("id"), M.get("id")),
       f"author.id={a.get('id') if isinstance(a, dict) else None!r} author_id={m.get('author_id')!r} user={M.get('id')!r}")
    if not avail("B21"):
        return
    _ids, r = hist(O_t, GID, "?limit=5")
    a2 = r.get("messages", 0, "author")
    ck(rid, "history item author is a UserObj", user_err(a2) is None, f"author: {user_err(a2)} ({r.where})")


# R11: ChannelObj = {id:int, workspace_id:int, name (no '#'), is_private/is_dm/is_archived: bool, topic: str}.
def t_R11():
    rid = "R11"

    def chk(label, ch, where, **want):
        e = chan_err(ch)
        for k, v in want.items():
            if e is None and not strict_eq(ch.get(k), v):
                e = f"{k}={short(ch.get(k))}, expected {short(v)}"
        return ck(rid, f"{label} is a valid ChannelObj", e is None, f"{e} ({where})")
    chk("general_channel", GEN, "POST /api/workspaces", name="general", workspace_id=WID, is_private=False, is_archived=False)
    r = api("POST", CR, {"name": uniq_slug("releven"), "topic": "t11"}, tok=O_t)
    if not ex(rid, "create channel -> 201 {channel}", r, 201, env={"channel"}):
        return
    cid = r.get("channel", "id")
    chk("create response channel", r.get("channel"), r.where, workspace_id=WID, is_private=False, is_archived=False, topic="t11")
    r = api("POST", CR, {"name": uniq_slug("releven-p"), "is_private": True}, tok=O_t)
    if ex(rid, "create private channel -> 201", r, 201, env={"channel"}):
        chk("private create response channel", r.get("channel"), r.where, is_private=True)
    for label, meth, path, tok, body, want in (
            ("join", "POST", f"/api/channels/{cid}/join", M_t, None, {}),
            ("PATCH", "PATCH", f"/api/channels/{cid}", M_t, {"topic": "t11b"}, {"topic": "t11b"}),
            ("leave", "POST", f"/api/channels/{cid}/leave", M_t, None, {}),
            ("archive", "POST", f"/api/channels/{cid}/archive", O_t, None, {"is_archived": True}),
            ("unarchive", "POST", f"/api/channels/{cid}/unarchive", O_t, None, {"is_archived": False})):
        r = api(meth, path, body, tok=tok)
        if ex(rid, f"{label} -> 200 {{channel}}", r, 200, env={"channel"}):
            chk(f"{label} response channel", r.get("channel"), r.where, id=cid, **want)
    d = detail(O_t, WS, "?include_archived=1")
    if ex(rid, "detail -> 200", d, 200, env=dkeys(), has=DETAIL_MIN):
        chs = d.get("channels") or []
        bad = next(((c.get("id") if isinstance(c, dict) else None, chan_err(c)) for c in chs if chan_err(c)), None)
        ck(rid, "every detail channels[] item is a ChannelObj", chs and bad is None, f"{bad if bad else 'empty channels'} ({d.where})")


# ---------------------------------------------------------------- B: channel management

# B1: POST /api/workspaces/{slug}/channels -> 201 {channel}; defaults; description ignored; creator is a member.
def t_B1():
    rid = "B1"
    name = uniq_slug("eng")
    r = api("POST", CR, {"name": name}, tok=O_t)
    if not ex(rid, "create {name} -> 201 {channel}", r, 201, env={"channel"}):
        return
    c = r.get("channel")
    for k, v in (("name", name), ("is_private", False), ("is_dm", False), ("is_archived", False), ("topic", ""), ("workspace_id", WID)):
        eqv(rid, f"channel.{k} == {v!r}", c.get(k), v, r.where)
    m = api("GET", f"/api/channels/{c.get('id')}/members", tok=O_t)
    if ex(rid, "members of the new channel -> 200", m, 200, env={"members"}):
        ck(rid, "creator is listed in the channel members", O.get("id") in (ids_of(m.get("members")) or []), f"member ids {short(ids_of(m.get('members')))} lack {O.get('id')} ({m.where})")
    r = api("POST", CR, {"name": uniq_slug("desc"), "description": "hello"}, tok=O_t)
    if ex(rid, "create with description -> 201", r, 201, env={"channel"}):
        eqv(rid, "description never fills topic (topic '')", r.get("channel", "topic"), "", r.where)
    r = api("POST", CR, {"name": uniq_slug("topic"), "topic": "Given topic"}, tok=O_t)
    if ex(rid, "create with topic -> 201", r, 201, env={"channel"}):
        eqv(rid, "topic stored as given", r.get("channel", "topic"), "Given topic", r.where)
    r = api("POST", CR, {"name": uniq_slug("bymember")}, tok=M_t)
    if ex(rid, "member creates a public channel -> 201", r, 201, env={"channel"}):
        m = api("GET", f"/api/channels/{r.get('channel', 'id')}/members", tok=M_t)
        ck(rid, "member creator is listed in its members", M.get("id") in (ids_of(m.get("members")) or []), f"got {m.status} ids {short(ids_of(m.get('members')))} ({m.where})")


# B2: name must fully match ^[a-z0-9-]{1,32}$ as sent (no lowercasing), else 400.
def t_B2():
    rid = "B2"
    for label, b in (("missing", {}), ("123 (not a string)", {"name": 123}), ("null", {"name": None}), ("''", {"name": ""}),
                     ("'Bad Name'", {"name": "Bad Name"}), ("'UPPER'", {"name": "UPPER"}), ("'under_score'", {"name": "under_score"}),
                     ("'dot.name'", {"name": "dot.name"}), ("'#hash'", {"name": "#hash"}), ("33 chars", {"name": "a" * 33})):
        ex(rid, f"name {label} -> 400", api("POST", CR, b, tok=O_t), 400)
    for nm in ("a" * 32, "x", "eng-2"):
        r = api("POST", CR, {"name": nm}, tok=O_t)
        if ex(rid, f"name {nm[:8]!r}{'(32 chars)' if len(nm) == 32 else ''} -> 201", r, 201, env={"channel"}):
            eqv(rid, "name stored exactly as sent", r.get("channel", "name"), nm, r.where)
    ex(rid, "'upper' is still free after 'UPPER' was rejected -> 201", api("POST", CR, {"name": "upper"}, tok=O_t), 201)
    sp = uniq_slug("sp")
    ex(rid, "name with surrounding spaces ' <name> ' -> 400 (never trimmed)", api("POST", CR, {"name": f" {sp} "}, tok=O_t), 400)


# B3: topic str <= 250 (len), stored as sent; null/omitted -> ''; is_private bool or null; PATCH validation.
def t_B3():
    rid = "B3"
    r = api("POST", CR, {"name": uniq_slug("tp-ok"), "topic": "T" * 250}, tok=M_t)
    cid = None
    if ex(rid, "create with 250-char topic -> 201", r, 201, env={"channel"}):
        eqv(rid, "250-char topic stored exactly", r.get("channel", "topic"), "T" * 250, r.where)
        cid = r.get("channel", "id")
    r = api("POST", CR, {"name": uniq_slug("tp-uni"), "topic": "é" * 250}, tok=M_t)
    ex(rid, "250 non-ASCII chars (500 bytes) -> 201 (len counts chars)", r, 201)
    bad = uniq_slug("tp-bad")
    ex(rid, "create with 251-char topic -> 400", api("POST", CR, {"name": bad, "topic": "T" * 251}, tok=M_t), 400)
    ex(rid, "same name after that 400 -> 201 (nothing was created)", api("POST", CR, {"name": bad}, tok=M_t), 201)
    ex(rid, "create with topic 123 -> 400", api("POST", CR, {"name": uniq_slug("tp-num"), "topic": 123}, tok=M_t), 400)
    r = api("POST", CR, {"name": uniq_slug("tp-sp"), "topic": "  padded topic  "}, tok=M_t)
    if ex(rid, "create with topic '  padded topic  ' -> 201", r, 201, env={"channel"}):
        eqv(rid, "topic stored exactly as sent (spaces kept)", r.get("channel", "topic"), "  padded topic  ", r.where)
    r = api("POST", CR, {"name": uniq_slug("tp-null"), "topic": None}, tok=M_t)
    if ex(rid, "create with topic null -> 201", r, 201, env={"channel"}):
        eqv(rid, "null topic becomes ''", r.get("channel", "topic"), "", r.where)
    for label, v in (("'yes'", "yes"), ("1", 1), ("'true'", "true")):
        ex(rid, f"is_private {label} -> 400", api("POST", CR, {"name": uniq_slug("ip"), "is_private": v}, tok=O_t), 400)
    for label, v in (("null", None), ("false", False)):
        r = api("POST", CR, {"name": uniq_slug("ip-ok"), "is_private": v}, tok=O_t)
        if ex(rid, f"is_private {label} -> 201", r, 201, env={"channel"}):
            eqv(rid, f"is_private {label} gives false", r.get("channel", "is_private"), False, r.where)
    if cid is None:
        raise CheckError("setup: no channel from the 250-char create, PATCH cases not run")
    p = f"/api/channels/{cid}"
    ex(rid, "PATCH topic 251 chars -> 400", api("PATCH", p, {"topic": "x" * 251}, tok=M_t), 400)
    d = detail(M_t, WS)
    eqv(rid, "topic unchanged after the 400 PATCH", (det_ch(d, cid) or {}).get("topic"), "T" * 250, d.where)
    r = api("PATCH", p, {"topic": "x" * 250}, tok=M_t)
    if ex(rid, "PATCH topic 250 chars -> 200", r, 200, env={"channel"}):
        eqv(rid, "PATCHed 250-char topic stored", r.get("channel", "topic"), "x" * 250, r.where)
    r = api("PATCH", p, {"topic": ""}, tok=M_t)
    if ex(rid, "PATCH topic '' -> 200", r, 200, env={"channel"}):
        eqv(rid, "PATCH '' clears the topic", r.get("channel", "topic"), "", r.where)
    r = api("PATCH", p, {"topic": " x "}, tok=M_t)
    if ex(rid, "PATCH topic ' x ' -> 200", r, 200, env={"channel"}):
        eqv(rid, "PATCHed topic stored exactly as sent (spaces kept)", r.get("channel", "topic"), " x ", r.where)
    api("PATCH", p, {"topic": ""}, tok=M_t)
    ex(rid, "PATCH topic null -> 400", api("PATCH", p, {"topic": None}, tok=M_t), 400)
    ex(rid, "PATCH topic 123 -> 400", api("PATCH", p, {"topic": 123}, tok=M_t), 400)
    d = detail(M_t, WS)
    eqv(rid, "topic still '' after the rejected PATCHes", (det_ch(d, cid) or {}).get("topic"), "", d.where)


# B4: duplicate name in the same workspace -> 409 (incl. 'general', archived, private, across nodes); other workspace ok.
def t_B4():
    rid = "B4"
    nm = uniq_slug("dup")
    ex(rid, "first create -> 201", api("POST", CR, {"name": nm}, tok=O_t), 201)
    ex(rid, "same name again -> 409", api("POST", CR, {"name": nm}, tok=O_t), 409)
    ex(rid, "same name by another member -> 409", api("POST", CR, {"name": nm}, tok=M_t), 409)
    ex(rid, "'general' (auto-created) -> 409", api("POST", CR, {"name": "general"}, tok=O_t), 409)
    pn = uniq_slug("pdup")
    ex(rid, "private create -> 201", api("POST", CR, {"name": pn, "is_private": True}, tok=O_t), 201)
    ex(rid, "public channel with a private channel's name -> 409", api("POST", CR, {"name": pn}, tok=O_t), 409)
    an = uniq_slug("arch")
    r = api("POST", CR, {"name": an}, tok=O_t)
    if ex(rid, "create -> 201", r, 201, env={"channel"}):
        archive(O_t, r.get("channel", "id"))
        ex(rid, "name of an archived channel -> 409", api("POST", CR, {"name": an}, tok=O_t), 409)
    sn = uniq_slug("shared")
    r1 = api("POST", CR, {"name": sn}, tok=O_t)
    r2 = api("POST", f"/api/workspaces/{W2.get('slug')}/channels", {"name": sn}, tok=O_t)
    if ex(rid, "name in W1 -> 201", r1, 201, env={"channel"}) and ex(rid, "same name in W2 -> 201", r2, 201, env={"channel"}):
        c1, c2 = r1.get("channel"), r2.get("channel")
        ck(rid, "different ids, each with its own workspace_id", c1.get("id") != c2.get("id") and strict_eq(c1.get("workspace_id"), WID) and strict_eq(c2.get("workspace_id"), W2.get("id")),
           f"W1 channel {c1.get('id')}/{c1.get('workspace_id')}, W2 channel {c2.get('id')}/{c2.get('workspace_id')} (ws ids {WID}, {W2.get('id')})")
    xn = uniq_slug("xnode")
    ex(rid, "create on node1 -> 201", api("POST", CR, {"name": xn}, tok=O_t, node=1), 201)
    ex(rid, "same name on node2 -> 409", api("POST", CR, {"name": xn}, tok=O_t, node=2), 409)


# B5: GET /api/workspaces/{slug} -> {workspace, channels (id asc, public + own private, no archived), read_state list}.
def t_B5():
    rid = "B5"
    pubx = mk_ch(O_t, WS, "pub-x")["id"]
    secx = mk_ch(O_t, WS, "secret-x", private=True)["id"]
    r = detail(M_t, WS, node=1)
    if not ex(rid, "member GET detail -> 200 {workspace, channels, read_state}", r, 200, env=dkeys(), has=DETAIL_MIN):
        return
    w = r.get("workspace") or {}
    ck(rid, "detail workspace is this workspace", strict_eq(w.get("id"), WID) and w.get("slug") == WS, f"workspace {short(w, 80)} ({r.where})")
    chs = r.get("channels")
    if not ck(rid, "channels is a list", isinstance(chs, list), f"channels={short(chs)} ({r.where})"):
        return
    ids = det_ids(r)
    ck(rid, "channels sorted by id ascending, no duplicates", ids == sorted(set(i for i in ids if i is not None)), f"ids {short(ids, 80)} ({r.where})")
    ck(rid, "channels[0] is #general", bool(chs) and isinstance(chs[0], dict) and chs[0].get("name") == "general", f"first {short(chs[0] if chs else None, 80)} ({r.where})")
    ck(rid, "a public channel the member never joined is listed", pubx in ids, f"{pubx} missing from {short(ids, 80)} ({r.where})")
    ck(rid, "private channels the member is not in are omitted", secx not in ids and PRIV["id"] not in ids, f"private {secx}/{PRIV['id']} listed ({r.where})")
    arch = [c.get("id") if isinstance(c, dict) else c for c in chs if not (isinstance(c, dict) and c.get("is_archived") is False)]
    ck(rid, "no archived channel without ?include_archived", not arch, f"entries with is_archived not false: {short(arch)} ({r.where})")
    if avail("B56"):
        ck(rid, "read_state is a list", isinstance(r.get("read_state"), list), f"read_state={short(r.get('read_state'))} ({r.where})")
    ro = detail(O_t, WS)
    if ex(rid, "owner GET detail -> 200", ro, 200, env=dkeys(), has=DETAIL_MIN):
        c = det_ch(ro, secx)
        ck(rid, "owner (member of secret-x) sees it with is_private true", c is not None and c.get("is_private") is True, f"secret-x entry {short(c, 80)} ({ro.where})")
        pub_o = {ch.get("id") for ch in ro.get("channels") or [] if isinstance(ch, dict) and ch.get("is_private") is False}
        miss = sorted(pub_o - set(ids))
        ck(rid, "member sees every public channel the owner sees", not miss, f"public channels missing for the member: {miss[:5]} ({r.where})")


# B6: ?include_private=1|true (any case), owner/admin only, adds private channels they are not in.
def t_B6():
    rid = "B6"
    need("admin")
    sec = mk_ch(O_t, WS, "secret6", private=True)["id"]
    for q in ("?include_private=1", "?include_private=true", "?include_private=TRUE"):
        r = detail(A_t, WS, q)
        if ex(rid, f"admin GET detail{q} -> 200", r, 200, env=dkeys(), has=DETAIL_MIN):
            ck(rid, f"admin with {q} sees a private channel they are not in", det_ch(r, sec) is not None, f"{sec} not in {short(det_ids(r), 70)} ({r.where})")
    for q in ("", "?include_private=0"):
        r = detail(A_t, WS, q)
        ck(rid, f"admin with '{q or 'no param'}' does not see it", r.status == 200 and det_ch(r, sec) is None, f"got {r.status}, listed={det_ch(r, sec) is not None} ({r.where})")
    r = detail(M_t, WS, "?include_private=1")
    ck(rid, "member with ?include_private=1 does not see it", r.status == 200 and det_ch(r, sec) is None, f"got {r.status}, listed={det_ch(r, sec) is not None} ({r.where})")
    pa = mk_ch(A_t, WS, "apriv6", private=True)["id"]
    r = detail(O_t, WS, "?include_private=1")
    ck(rid, "owner with ?include_private=1 sees an admin's private channel", det_ch(r, pa) is not None, f"got {r.status}, {pa} not listed ({r.where})")
    r = detail(O_t, WS)
    ck(rid, "owner without the param does not see it", r.status == 200 and det_ch(r, pa) is None, f"got {r.status}, listed={det_ch(r, pa) is not None} ({r.where})")


# B7: archived channels omitted unless ?include_archived=1|true (case-insensitive); private visibility still applies.
def t_B7():
    rid = "B7"
    c = mk_ch(O_t, WS, "arch7")["id"]
    pc = mk_ch(O_t, WS, "parch7", private=True)["id"]
    archive(O_t, c)
    archive(O_t, pc)
    r = detail(M_t, WS)
    ck(rid, "archived channel omitted by default", r.status == 200 and det_ch(r, c) is None, f"got {r.status}, listed={det_ch(r, c) is not None} ({r.where})")
    for q in ("?include_archived=1", "?include_archived=true", "?include_archived=True"):
        r = detail(M_t, WS, q)
        if ex(rid, f"detail{q} -> 200", r, 200, env=dkeys(), has=DETAIL_MIN):
            ch = det_ch(r, c)
            ck(rid, f"{q} lists it with is_archived true", ch is not None and ch.get("is_archived") is True, f"entry {short(ch, 80)} ({r.where})")
            ck(rid, f"{q} still hides an archived private channel the member is not in", det_ch(r, pc) is None, f"private {pc} listed ({r.where})")
    for q in ("?include_archived=0", "?include_archived=false", "?include_archived=yes"):
        r = detail(M_t, WS, q)
        ck(rid, f"{q} omits it", r.status == 200 and det_ch(r, c) is None, f"got {r.status}, listed={det_ch(r, c) is not None} ({r.where})")
    r = detail(O_t, WS, "?include_archived=1")
    ck(rid, "owner (a member) with =1 sees the archived private channel", det_ch(r, pc) is not None, f"got {r.status}, {pc} not listed ({r.where})")


# B8: unknown slug 404; outsider: open workspace -> 200 (public channels only), invite_only -> 403.
def t_B8():
    rid = "B8"
    r = detail(X_t, WS)
    if ex(rid, "outsider GET open workspace detail -> 200", r, 200, env=dkeys(), has=DETAIL_MIN):
        chs = r.get("channels") or []
        ck(rid, "outsider sees public channels only", bool(chs) and all(isinstance(c, dict) and c.get("is_private") is False for c in chs), f"{len(chs)} channels, private ids {[c.get('id') for c in chs if isinstance(c, dict) and c.get('is_private') is not False][:3]} ({r.where})")
        ck(rid, "outsider sees a public channel (PUB)", det_ch(r, PUB["id"]) is not None, f"{PUB['id']} not listed ({r.where})")
        if avail("B56"):
            rs = r.get("read_state")
            ck(rid, "outsider read_state has one entry per listed channel", isinstance(rs, list) and len(rs) == len(chs), f"read_state {short(rs)} for {len(chs)} channels ({r.where})")
    r = detail(X_t, WS, "?include_private=1")
    ck(rid, "outsider with ?include_private=1 still sees no private channel", r.status == 200 and det_ch(r, PRIV["id"]) is None, f"got {r.status} ({r.where})")
    if avail("B21"):
        ex(rid, "detail did not onboard the outsider (GEN history still 403)", api("GET", f"/api/channels/{GID}/messages", tok=X_t), 403)
    w3, _gen3 = mk_ws(O_t, "inv8")
    act("PATCH", f"/api/workspaces/{w3.get('slug')}", O_t, {"join_mode": "invite_only"}, what="PATCH join_mode invite_only")
    ex(rid, "outsider GET invite_only workspace detail -> 403", detail(X_t, w3.get("slug")), 403)
    ex(rid, "owner GET invite_only workspace detail -> 200", detail(O_t, w3.get("slug")), 200, env=dkeys(), has=DETAIL_MIN)
    ex(rid, "unknown slug -> 404", detail(X_t, f"nope-{secrets.token_hex(4)}"), 404)
    ex(rid, "unknown slug (as owner) -> 404", detail(O_t, f"nope-{secrets.token_hex(4)}"), 404)


# B9: can_access = channel member, or public channel + role owner/admin/member. Gates reads and writes (403).
def t_B9():
    rid = "B9"
    P, Q = PUB["id"], PRIV["id"]
    if avail("B21"):
        ex(rid, "member reads a public channel without joining -> 200", api("GET", f"/api/channels/{P}/messages", tok=M_t), 200)
    if avail("B15"):
        ex(rid, "member posts in a public channel without joining -> 201", api("POST", f"/api/channels/{P}/messages", {"body": "m in pub"}, tok=M_t), 201)
        r = api("GET", f"/api/channels/{P}/members", tok=O_t)
        ck(rid, "posting did not add the poster to the channel", r.status == 200 and M.get("id") not in (ids_of(r.get("members")) or []), f"got {r.status} ids {short(ids_of(r.get('members')))} ({r.where})")
    QM = fixture_msg("priv").get("id") if avail("B15") else None
    GM = fixture_msg("gen").get("id") if avail("B15") else None
    cases = [("B21", "GET messages", "GET", f"/api/channels/{Q}/messages", None), ("B32", "GET pins", "GET", f"/api/channels/{Q}/pins", None),
             ("B12", "GET members", "GET", f"/api/channels/{Q}/members", None), ("B51", "GET read", "GET", f"/api/channels/{Q}/read", None),
             ("B54", "POST read", "POST", f"/api/channels/{Q}/read", {"last_read_event_id": 0}),
             ("B15", "POST message", "POST", f"/api/channels/{Q}/messages", {"body": "x"})]
    if QM is not None:
        cases += [("B27", "GET replies of a PRIV message", "GET", f"/api/messages/{QM}/replies", None),
                  ("B30", "pin a PRIV message", "POST", f"/api/messages/{QM}/pin", None),
                  ("B43", "react to a PRIV message", "POST", f"/api/messages/{QM}/reactions", {"emoji": "eyes"})]
    for owner, label, meth, path, body in cases:
        if avail(owner):
            ex(rid, f"member not in PRIV: {label} -> 403", api(meth, path, body, tok=M_t), 403)
    cases = [("B21", "GET GEN messages", "GET", f"/api/channels/{GID}/messages", None), ("B15", "POST to GEN", "POST", f"/api/channels/{GID}/messages", {"body": "x"}),
             ("B12", "GET GEN members", "GET", f"/api/channels/{GID}/members", None), ("B32", "GET GEN pins", "GET", f"/api/channels/{GID}/pins", None),
             ("B51", "GET GEN read", "GET", f"/api/channels/{GID}/read", None)]
    if GM is not None:
        cases += [("B27", "GET replies of a GEN message", "GET", f"/api/messages/{GM}/replies", None)]
    for owner, label, meth, path, body in cases:
        if avail(owner):
            ex(rid, f"outsider: {label} -> 403", api(meth, path, body, tok=X_t), 403)
    if QM is not None and avail("B21"):
        ids, r = hist(O_t, Q)
        ck(rid, "owner (member) reads PRIV -> 200 with its message", r.status == 200 and ids is not None and QM in ids, f"got {r.status} ids {short(ids)} ({r.where})")
    need("guest")
    if avail("B15"):
        ex(rid, "guest posts in GEN (a channel they are in) -> 201", api("POST", f"/api/channels/{GID}/messages", {"body": "guest hi"}, tok=G_t), 201)
    if avail("B21"):
        ex(rid, "guest reads GEN -> 200", api("GET", f"/api/channels/{GID}/messages", tok=G_t), 200)
        ex(rid, "guest reads a public channel they are not in -> 403", api("GET", f"/api/channels/{P}/messages", tok=G_t), 403)
    if avail("B15"):
        ex(rid, "guest posts in a public channel they are not in -> 403", api("POST", f"/api/channels/{P}/messages", {"body": "x"}, tok=G_t), 403)
    if avail("B32"):
        ex(rid, "guest GET pins of a public channel they are not in -> 403", api("GET", f"/api/channels/{P}/pins", tok=G_t), 403)
    need("admin")
    if avail("B21"):
        ex(rid, "admin not in PRIV reads it -> 403", api("GET", f"/api/channels/{Q}/messages", tok=A_t), 403)


# B10: PATCH /api/channels/{id} {topic}: channel member or the current owner -> 200 {channel}; others 403; only topic changes.
def t_B10():
    rid = "B10"
    c = mk_ch(M_t, WS, "cm10")["id"]
    p = f"/api/channels/{c}"
    r = api("PATCH", p, {"topic": "Release planning"}, tok=M_t, node=0)
    if ex(rid, "member PATCHes topic on node0 -> 200 {channel}", r, 200, env={"channel"}):
        eqv(rid, "response topic set", r.get("channel", "topic"), "Release planning", r.where)
        eqv(rid, "response channel id", r.get("channel", "id"), c, r.where)
    d = detail(M_t, WS, node=2)
    eqv(rid, "new topic visible in the detail on node2", (det_ch(d, c) or {}).get("topic"), "Release planning", d.where)
    r = api("PATCH", p, {"topic": "Owner set"}, tok=O_t)
    if ex(rid, "owner (not a channel member) PATCHes -> 200", r, 200, env={"channel"}):
        eqv(rid, "owner's topic applied", r.get("channel", "topic"), "Owner set", r.where)
    ex(rid, "member who is not in the channel -> 403", api("PATCH", p, {"topic": "nope"}, tok=N_t), 403)
    ex(rid, "outsider -> 403", api("PATCH", p, {"topic": "nope"}, tok=X_t), 403)
    r = api("PATCH", p, {"name": "renamed", "is_private": True, "is_archived": True}, tok=M_t)
    if ex(rid, "PATCH {name, is_private, is_archived} -> 200 (ignored)", r, 200, env={"channel"}):
        ch = r.get("channel") or {}
        ck(rid, "name/is_private/is_archived/topic unchanged", ch.get("name") != "renamed" and ch.get("is_private") is False and ch.get("is_archived") is False and ch.get("topic") == "Owner set", f"channel {short(ch, 110)} ({r.where})")
    r = api("PATCH", p, {}, tok=M_t)
    if ex(rid, "PATCH {} -> 200", r, 200, env={"channel"}):
        eqv(rid, "PATCH {} changes nothing", r.get("channel", "topic"), "Owner set", r.where)
    d = detail(M_t, WS)
    eqv(rid, "topic after the rejected PATCHes is still the owner's", (det_ch(d, c) or {}).get("topic"), "Owner set", d.where)
    ex(rid, "unknown channel -> 404", api("PATCH", f"/api/channels/{BIG}", {"topic": "x"}, tok=O_t), 404)
    need("guest")
    ex(rid, "guest who is not in the channel -> 403", api("PATCH", p, {"topic": "nope"}, tok=G_t), 403)
    need("admin")
    ex(rid, "admin who is not in the channel -> 403", api("PATCH", p, {"topic": "nope"}, tok=A_t), 403)
    pa = mk_ch(A_t, WS, "apriv10", private=True)["id"]
    r = api("PATCH", f"/api/channels/{pa}", {"topic": "owner on private"}, tok=O_t)
    if ex(rid, "owner PATCHes a private channel they are not in -> 200", r, 200, env={"channel"}):
        eqv(rid, "owner's topic on the private channel", r.get("channel", "topic"), "owner on private", r.where)
    ex(rid, "member not in that private channel -> 403", api("PATCH", f"/api/channels/{pa}", {"topic": "x"}, tok=M_t), 403)


# B11: POST /api/channels/{id}/leave -> 200 {channel}, idempotent; #general and archived allowed; unknown 404.
def t_B11():
    rid = "B11"
    c = mk_ch(O_t, WS, "leave11")["id"]
    join(M_t, c)
    r = api("POST", f"/api/channels/{c}/leave", tok=M_t)
    if ex(rid, "member leaves -> 200 {channel}", r, 200, env={"channel"}):
        eqv(rid, "leave response channel.id", r.get("channel", "id"), c, r.where)
    m = api("GET", f"/api/channels/{c}/members", tok=O_t)
    ck(rid, "leaver no longer in the members list", m.status == 200 and M.get("id") not in (ids_of(m.get("members")) or []), f"got {m.status} ids {short(ids_of(m.get('members')))} ({m.where})")
    r = api("POST", f"/api/channels/{c}/leave", tok=M_t)
    if ex(rid, "leave again -> 200 {channel}", r, 200, env={"channel"}):
        eqv(rid, "repeat leave returns the channel", r.get("channel", "id"), c, r.where)
    ex(rid, "leave a channel never joined -> 200", api("POST", f"/api/channels/{c}/leave", tok=N_t), 200, env={"channel"})
    ex(rid, "leave unknown channel -> 404", api("POST", f"/api/channels/{BIG}/leave", tok=M_t), 404)
    c2 = mk_ch(O_t, WS, "leave11a")["id"]
    join(M_t, c2)
    archive(O_t, c2)
    ex(rid, "leave an archived channel -> 200", api("POST", f"/api/channels/{c2}/leave", tok=M_t), 200, env={"channel"})
    need("admin")
    ex(rid, "admin leaves #general -> 200", api("POST", f"/api/channels/{GID}/leave", tok=A_t), 200, env={"channel"})
    ex(rid, "admin re-joins #general -> 200", api("POST", f"/api/channels/{GID}/join", tok=A_t), 200)
    p = mk_ch(A_t, WS, "p11", private=True)["id"]
    q = mk_ch(A_t, WS, "q11")["id"]
    ex(rid, "admin leaves own private channel -> 200", api("POST", f"/api/channels/{p}/leave", tok=A_t), 200)
    ex(rid, "admin leaves own public channel -> 200", api("POST", f"/api/channels/{q}/leave", tok=A_t), 200)
    d = detail(A_t, WS)
    ck(rid, "left private channel gone from the leaver's detail", d.status == 200 and det_ch(d, p) is None, f"got {d.status}, listed={det_ch(d, p) is not None} ({d.where})")
    ck(rid, "left public channel still listed", det_ch(d, q) is not None, f"{q} missing ({d.where})")
    ex(rid, "re-join the left private channel -> 403", api("POST", f"/api/channels/{p}/join", tok=A_t), 403)
    ex(rid, "re-join the left public channel -> 200", api("POST", f"/api/channels/{q}/join", tok=A_t), 200)


# B12: GET /api/channels/{id}/members -> 200 {members: [UserObj]} = current members; access per B9; unknown 404.
def t_B12():
    rid = "B12"
    c = mk_ch(O_t, WS, "mem12")["id"]
    join(M_t, c)
    join(N_t, c)
    act("POST", f"/api/channels/{c}/leave", N_t, what="N leaves")
    r = api("GET", f"/api/channels/{c}/members", tok=M_t)
    if ex(rid, "GET members -> 200 {members}", r, 200, env={"members"}):
        mem = r.get("members")
        ids = ids_of(mem) or []
        ck(rid, "members are exactly {creator, joiner} (leaver excluded)", sorted(i for i in ids if i is not None) == sorted([O.get("id"), M.get("id")]) and len(ids) == 2, f"ids {ids}, expected {[O.get('id'), M.get('id')]} ({r.where})")
        bad = next((user_err(u) for u in mem or [] if user_err(u)), None)
        ck(rid, "each item is a UserObj", bad is None, f"{bad} ({r.where})")
    ex(rid, "outsider -> 403", api("GET", f"/api/channels/{c}/members", tok=X_t), 403)
    ex(rid, "unknown channel -> 404", api("GET", f"/api/channels/{BIG}/members", tok=M_t), 404)
    ex(rid, "member not in PRIV -> 403", api("GET", f"/api/channels/{PRIV['id']}/members", tok=M_t), 403)
    ex(rid, "owner (member of PRIV) -> 200", api("GET", f"/api/channels/{PRIV['id']}/members", tok=O_t), 200, env={"members"})
    need("guest")
    ex(rid, "guest on a public channel they are not in -> 403", api("GET", f"/api/channels/{c}/members", tok=G_t), 403)
    need("admin")
    pa = mk_ch(A_t, WS, "apriv12", private=True)["id"]
    ex(rid, "member not in the admin's private channel -> 403", api("GET", f"/api/channels/{pa}/members", tok=M_t), 403)
    ex(rid, "admin creator of that private channel -> 200", api("GET", f"/api/channels/{pa}/members", tok=A_t), 200, env={"members"})


# B13: archive/unarchive by the current workspace owner only -> 200 {channel}; idempotent; others 403; unknown 404.
def t_B13():
    rid = "B13"
    c = mk_ch(M_t, WS, "arc13")["id"]
    ex(rid, "channel creator (a member) archives -> 403", api("POST", f"/api/channels/{c}/archive", tok=M_t), 403)
    ex(rid, "outsider archives -> 403", api("POST", f"/api/channels/{c}/archive", tok=X_t), 403)
    for label, tok in (("first", O_t), ("again", O_t)):
        r = api("POST", f"/api/channels/{c}/archive", tok=tok)
        if ex(rid, f"owner (not a member) archives ({label}) -> 200 {{channel}}", r, 200, env={"channel"}):
            eqv(rid, f"is_archived true ({label})", r.get("channel", "is_archived"), True, r.where)
    ex(rid, "member unarchives -> 403", api("POST", f"/api/channels/{c}/unarchive", tok=M_t), 403)
    d = detail(O_t, WS, "?include_archived=1")
    eqv(rid, "still archived after the 403", (det_ch(d, c) or {}).get("is_archived"), True, d.where)
    for label in ("first", "again"):
        r = api("POST", f"/api/channels/{c}/unarchive", tok=O_t)
        if ex(rid, f"owner unarchives ({label}) -> 200", r, 200, env={"channel"}):
            eqv(rid, f"is_archived false ({label})", r.get("channel", "is_archived"), False, r.where)
    d = detail(M_t, WS)
    eqv(rid, "detail shows the channel active", (det_ch(d, c) or {}).get("is_archived"), False, d.where)
    ex(rid, "archive unknown channel -> 404", api("POST", f"/api/channels/{BIG}/archive", tok=O_t), 404)
    ex(rid, "unarchive unknown channel -> 404", api("POST", f"/api/channels/{BIG}/unarchive", tok=O_t), 404)
    w3, gen3 = mk_ws(O_t, "arc13w")
    r = api("POST", f"/api/channels/{gen3.get('id')}/archive", tok=O_t)
    if ex(rid, "owner archives #general -> 200", r, 200, env={"channel"}):
        eqv(rid, "#general is_archived true", r.get("channel", "is_archived"), True, r.where)
        ex(rid, "owner unarchives #general -> 200", api("POST", f"/api/channels/{gen3.get('id')}/unarchive", tok=O_t), 200)
    need("guest")
    ex(rid, "guest archives -> 403", api("POST", f"/api/channels/{c}/archive", tok=G_t), 403)
    need("admin")
    ex(rid, "admin archives -> 403", api("POST", f"/api/channels/{c}/archive", tok=A_t), 403)
    archive(O_t, c)
    ex(rid, "admin unarchives -> 403", api("POST", f"/api/channels/{c}/unarchive", tok=A_t), 403)
    d = detail(O_t, WS, "?include_archived=1")
    eqv(rid, "still archived after the admin's 403", (det_ch(d, c) or {}).get("is_archived"), True, d.where)
    pa = mk_ch(A_t, WS, "apriv13", private=True)["id"]
    r = api("POST", f"/api/channels/{pa}/archive", tok=O_t)
    if ex(rid, "owner archives a private channel they are not in -> 200", r, 200, env={"channel"}):
        eqv(rid, "private channel is_archived true", r.get("channel", "is_archived"), True, r.where)
        ex(rid, "owner unarchives it -> 200", api("POST", f"/api/channels/{pa}/unarchive", tok=O_t), 200)


# B14: archived channel -> 423 on every write (post, reply, PATCH, join, pin/unpin, edit/delete, react); reads keep working.
def t_B14():
    rid = "B14"
    c = mk_ch(M_t, WS, "arc14")["id"]
    join(O_t, c)
    tk = tokn("ar")
    m = post(M_t, c, f"archived {tk}")["id"] if avail("B15") else None
    r14 = post(M_t, c, "reply before archive", parent=m)["id"] if m is not None and avail("B19") else None
    if m is not None and avail("B30"):
        act("POST", f"/api/messages/{m}/pin", O_t, what="pin before archive")
    if m is not None and avail("B43"):
        act("POST", f"/api/messages/{m}/reactions", O_t, {"emoji": "eyes"}, what="react before archive")
    archive(O_t, c)
    cases = [("B15", "member posts", "POST", f"/api/channels/{c}/messages", M_t, {"body": "x"}),
             ("B15", "owner posts", "POST", f"/api/channels/{c}/messages", O_t, {"body": "x"}),
             ("B15", "outsider posts {}", "POST", f"/api/channels/{c}/messages", X_t, {})]
    if m is not None:
        cases += [("B19", "reply", "POST", f"/api/channels/{c}/messages", M_t, {"body": "x", "parent_id": m})]
    cases += [("B10", "member PATCHes topic", "PATCH", f"/api/channels/{c}", M_t, {"topic": "x"}),
              ("B10", "owner PATCHes topic", "PATCH", f"/api/channels/{c}", O_t, {"topic": "x"}),
              ("A13", "non-member joins", "POST", f"/api/channels/{c}/join", N_t, None)]
    if m is not None:
        cases += [("B30", "pin (already pinned)", "POST", f"/api/messages/{m}/pin", M_t, None),
                  ("B31", "unpin", "DELETE", f"/api/messages/{m}/pin", O_t, None),
                  ("B43", "react", "POST", f"/api/messages/{m}/reactions", M_t, {"emoji": "tada"}),
                  ("B43", "unreact", "DELETE", f"/api/messages/{m}/reactions/eyes", O_t, None),
                  ("B42", "author edits", "PATCH", f"/api/messages/{m}", M_t, {"body": "edited"}),
                  ("B42", "author deletes", "DELETE", f"/api/messages/{m}", M_t, None)]
    for owner, label, meth, path, tok, body in cases:
        if avail(owner):
            ex(rid, f"archived: {label} -> 423", api(meth, path, body, tok=tok), 423)
    if m is not None and avail("B21"):
        ids, r = hist(M_t, c)
        ck(rid, "archived: GET messages -> 200 and still lists the message", r.status == 200 and ids is not None and m in ids, f"got {r.status} ids {short(ids)} ({r.where})")
        if avail("B43"):
            hm = next((x for x in r.get("messages") or [] if isinstance(x, dict) and x.get("id") == m), {})
            ck(rid, "rejected writes changed nothing (body, reactions)", hm.get("body") == f"archived {tk}" and [x.get("emoji") for x in hm.get("reactions") or [] if isinstance(x, dict)] == ["eyes"],
               f"message {short(hm, 100)} ({r.where})")
    ex(rid, "archived: GET members -> 200", api("GET", f"/api/channels/{c}/members", tok=M_t), 200)
    if m is not None and avail("B30", "B32"):
        pids, r = pinlist(M_t, c)
        ck(rid, "archived: GET pins -> 200 with the pin", r.status == 200 and pids == [m], f"got {r.status} pins {short(pids)} ({r.where})")
    if avail("B51"):
        ex(rid, "archived: GET read -> 200", api("GET", f"/api/channels/{c}/read", tok=M_t), 200)
    if avail("B54"):
        ex(rid, "archived: POST read -> 200", rpost(M_t, c, 0), 200)
    if r14 is not None and avail("B27"):
        rids, r = replies(M_t, m)
        ck(rid, "archived: GET replies -> 200", r.status == 200 and rids == [r14], f"got {r.status} ids {short(rids)} ({r.where})")
    if m is not None and avail("B28"):
        sids, r = search(M_t, tk)
        ck(rid, "archived: search still finds the message", r.status == 200 and sids is not None and m in sids, f"got {r.status} ids {short(sids)} ({r.where})")
    ex(rid, "archived: owner leaves -> 200", api("POST", f"/api/channels/{c}/leave", tok=O_t), 200)
    unarchive(O_t, c)
    if avail("B15"):
        ex(rid, "after unarchive the member posts -> 201", api("POST", f"/api/channels/{c}/messages", {"body": "back"}, tok=M_t), 201)


# ---------------------------------------------------------------- B: messages, history, paging

# B15: POST messages -> 201 {message}: body verbatim, ids, parent_id null, files [], unknown keys ignored, file_ids -> 400.
def t_B15():
    rid = "B15"
    c = mk_ch(O_t, WS, "msg15")["id"]
    r = api("POST", f"/api/channels/{c}/messages", {"body": "hello world"}, tok=O_t)
    if ex(rid, "post 'hello world' -> 201 {message}", r, 201, env={"message"}):
        m = r.get("message")
        for k, v in (("body", "hello world"), ("channel_id", c), ("author_id", O.get("id")), ("parent_id", None)):
            eqv(rid, f"message.{k}", m.get(k), v, r.where)
    weird = "  héllo 👋\n<b>x</b> & y  "
    r = api("POST", f"/api/channels/{c}/messages", {"body": weird}, tok=O_t)
    if ex(rid, "post unicode/newline/HTML body -> 201", r, 201, env={"message"}):
        eqv(rid, "body verbatim in the response (no trim/escape)", r.get("message", "body"), weird, r.where)
        mid = r.get("message", "id")
        _ids, h = hist(O_t, c)
        hb = next((x.get("body") for x in h.get("messages") or [] if isinstance(x, dict) and x.get("id") == mid), None)
        eqv(rid, "body verbatim in the history", hb, weird, h.where)
    r = api("POST", f"/api/channels/{c}/messages", {"body": "a" * 4000}, tok=O_t)
    if ex(rid, "post 4000-char body -> 201", r, 201, env={"message"}):
        eqv(rid, "4000-char body kept", len(r.get("message", "body") or ""), 4000, r.where)
    r = api("POST", f"/api/channels/{c}/messages", {"body": "a", "parent_id": None, "file_ids": [], "blocks": [{"type": "section", "text": "hi"}], "extra": 1}, tok=O_t)
    if ex(rid, "post with parent_id null, file_ids [], blocks, extra key -> 201", r, 201, env={"message"}):
        eqv(rid, "files [] and parent_id null", [r.get("message", "files"), r.get("message", "parent_id")], [[], None], r.where)
    r = api("POST", f"/api/channels/{c}/messages", {"body": "a", "file_ids": None}, tok=O_t)
    if ex(rid, "post with file_ids null -> 201", r, 201, env={"message"}):
        eqv(rid, "files []", r.get("message", "files"), [], r.where)
    before, _h = hist(O_t, c)
    ex(rid, "post with file_ids [1] (not the caller's upload) -> 400", api("POST", f"/api/channels/{c}/messages", {"body": "a", "file_ids": [1]}, tok=O_t), 400)
    after, h = hist(O_t, c)
    ck(rid, "nothing stored by the file_ids 400", before == after, f"history {short(before)} -> {short(after)} ({h.where})")


# B16: body missing, '', whitespace-only or not a string -> 400; nothing stored.
def t_B16():
    rid = "B16"
    c = mk_ch(O_t, WS, "msg16")["id"]
    post(O_t, c, "keep")
    before, _h = hist(O_t, c)
    p = f"/api/channels/{c}/messages"
    for label, b in (("''", {"body": ""}), ("missing", {}), ("'   '", {"body": "   "}), ("'\\n\\t '", {"body": "\n\t "}), ("123", {"body": 123}),
                     ("null", {"body": None}), ("true", {"body": True}), ("[]", {"body": []}), ("{}", {"body": {}})):
        ex(rid, f"body {label} -> 400", api("POST", p, b, tok=O_t), 400)
    ex(rid, "no request body at all -> 400", api("POST", p, tok=O_t), 400)
    after, h = hist(O_t, c)
    ck(rid, "history unchanged after the 400s", before is not None and before == after, f"history {short(before)} -> {short(after)} ({h.where})")


_FIVE = {}


def five_places():
    """One message seen in the 5 places a MessageObj appears: POST, history, replies, search, pins."""
    if _FIVE:
        return _FIVE
    c = mk_ch(O_t, WS, "msg17")["id"]
    join(M_t, c)
    tk = tokn("pt")
    r = api("POST", f"/api/channels/{c}/messages", {"body": f"plain text {tk}"}, tok=O_t)
    if not ok2xx(r, 201) or not isinstance(r.get("message"), dict):
        raise sfail("post 'plain text'", r, "201 {message}")
    m = r.get("message")
    rep_m = post(O_t, c, f"reply {tk}", parent=m.get("id"))
    if avail("B30"):
        act("POST", f"/api/messages/{m.get('id')}/pin", O_t, what="pin")
    h = api("GET", f"/api/channels/{c}/messages", tok=O_t)
    rr = api("GET", f"/api/messages/{m.get('id')}/replies", tok=O_t)
    places = [
        ("POST message", r.where, m),
        ("messages[]", h.where, next((x for x in h.get("messages") or [] if isinstance(x, dict) and x.get("id") == m.get("id")), None)),
        ("replies[]", rr.where, next((x for x in rr.get("replies") or [] if isinstance(x, dict) and x.get("id") == rep_m.get("id")), None))]
    if avail("B28"):
        s = api("GET", f"/api/search?q={tk}", tok=O_t)
        places.append(("results[]", s.where, next((x for x in s.get("results") or [] if isinstance(x, dict) and x.get("id") == m.get("id")), None)))
    if avail("B30", "B32"):
        pn = api("GET", f"/api/channels/{c}/pins", tok=O_t)
        places.append(("pins[].message", pn.where, next((x.get("message") for x in pn.get("pins") or [] if isinstance(x, dict) and pin_id(x) == m.get("id")), None)))
    _FIVE.update(c=c, tk=tk, m=m, post_r=r, reply=rep_m, places=places)
    return _FIVE


# B17: MessageObj has 12 keys everywhere; author UserObj; fresh values; reactions ordered; responses show current state.
def t_B17():
    rid = "B17"
    f = five_places()
    m, where = f["m"], f["post_r"].where
    e = msg_err(m)
    ck(rid, "POST message is a full MessageObj", e is None, f"{e} ({where})")
    want = {"channel_id": f["c"], "author_id": O.get("id"), "body": f"plain text {f['tk']}", "parent_id": None, "reply_count": 0,
            "edited_at": None, "files": [], "reactions": [], "mentions": []}
    for k, v in want.items():
        eqv(rid, f"new message {k} == {v!r}", m.get(k), v, where)
    ck(rid, "created_at is a string", isinstance(m.get("created_at"), str), f"created_at={m.get('created_at')!r} ({where})")
    for label, w, obj in f["places"][1:]:
        e = msg_err(obj) if obj is not None else "message not found in the list"
        ck(rid, f"{label} item is a full MessageObj (12 keys)", e is None, f"{e} ({w})")
    mid = m.get("id")
    if avail("B43"):
        act("POST", f"/api/messages/{mid}/reactions", M_t, {"emoji": "zzz"}, what="react zzz")
        act("POST", f"/api/messages/{mid}/reactions", O_t, {"emoji": "aaa"}, what="react aaa")
        r = act("POST", f"/api/messages/{mid}/reactions", O_t, {"emoji": "zzz"}, what="react zzz again")
        em = [x.get("emoji") for x in r.get("reactions") or [] if isinstance(x, dict)]
        eqv(rid, "reactions ordered by first use (zzz before aaa)", em, ["zzz", "aaa"], r.where)
    upto("B42")
    nb = f"edited {tokn('ed')}"
    act("PATCH", f"/api/messages/{mid}", O_t, {"body": nb}, what="edit")
    _ids, h = hist(O_t, f["c"])
    hm = next((x for x in h.get("messages") or [] if isinstance(x, dict) and x.get("id") == mid), {})
    ck(rid, "after edit the history shows the new body + edited_at", hm.get("body") == nb and hm.get("edited_at") is not None, f"history item {short(hm, 100)} ({h.where})")
    zz = next((x for x in hm.get("reactions") or [] if isinstance(x, dict) and x.get("emoji") == "zzz"), {})
    upto("B43")
    ck(rid, "history reactions current: zzz count 2 by both users", zz.get("count") == 2 and sorted(zz.get("user_ids") or []) == sorted([O.get("id"), M.get("id")]), f"zzz entry {short(zz, 90)} ({h.where})")
    if avail("B28"):
        _ids, s = search(O_t, nb)
        sm = (s.get("results") or [{}])[0] if s.get("results") else {}
        ck(rid, "after edit search shows the new body", isinstance(sm, dict) and sm.get("id") == mid and sm.get("body") == nb, f"results {short(s.get('results'), 90)} ({s.where})")
    if avail("B30", "B32"):
        _ids, p = pinlist(O_t, f["c"])
        pm = next((x.get("message") for x in p.get("pins") or [] if isinstance(x, dict) and pin_id(x) == mid), {}) or {}
        ck(rid, "after edit pins[].message shows the new body", pm.get("body") == nb, f"pinned message {short(pm, 90)} ({p.where})")


# B18: no MessageObj in a REST response carries event_id.
def t_B18():
    rid = "B18"
    f = five_places()
    for label, w, obj in f["places"]:
        ck(rid, f"{label} has no event_id key", isinstance(obj, dict) and "event_id" not in obj, f"{'event_id present' if isinstance(obj, dict) else 'message not found'} ({w})")


# B19: replies: parent_id must be a live message of the same channel (404 unknown/deleted, 400 other channel/bad type).
def t_B19():
    rid = "B19"
    c = mk_ch(O_t, WS, "msg19")["id"]
    p = f"/api/channels/{c}/messages"
    P = post(O_t, c, "parent")["id"]
    r = api("POST", p, {"body": "r1", "parent_id": P}, tok=O_t)
    r1 = None
    if ex(rid, "reply {body, parent_id:P} -> 201", r, 201, env={"message"}):
        eqv(rid, "reply parent_id == P, channel_id == channel", [r.get("message", "parent_id"), r.get("message", "channel_id")], [P, c], r.where)
        r1 = r.get("message", "id")
    if r1 is not None:
        r = api("POST", p, {"body": "r2", "parent_id": r1}, tok=O_t)
        if ex(rid, "reply to a reply -> 201 (stored as given)", r, 201, env={"message"}):
            eqv(rid, "nested reply parent_id == r1", r.get("message", "parent_id"), r1, r.where)
    D = None
    if avail("B42"):
        D = post(O_t, c, "to delete")["id"]
        delmsg(O_t, D)
    hb, _h = hist(O_t, c)
    rb, _r = replies(O_t, P)
    ex(rid, "parent_id 999999999 -> 404", api("POST", p, {"body": "x", "parent_id": BIG}, tok=O_t), 404)
    if D is not None:
        ex(rid, "deleted parent -> 404", api("POST", p, {"body": "x", "parent_id": D}, tok=O_t), 404)
    ex(rid, "parent in another channel -> 400", api("POST", p, {"body": "x", "parent_id": fixture_msg("pub").get("id")}, tok=O_t), 400)
    for label, v in (("true", True), ("{}", {}), ("[]", []), ("'abc'", "abc")):
        ex(rid, f"parent_id {label} -> 400", api("POST", p, {"body": "x", "parent_id": v}, tok=O_t), 400)
    ha, h = hist(O_t, c)
    ra, rr = replies(O_t, P)
    ck(rid, "nothing stored by the rejected replies", hb == ha and rb == ra, f"history {short(hb)}->{short(ha)}, replies {short(rb)}->{short(ra)} ({h.where})")


# B20: reply_count = live direct replies, the same in history, pins and search; delete lowers it.
def t_B20():
    rid = "B20"
    c = mk_ch(O_t, WS, "msg20")["id"]
    tk = tokn("rc")
    P = post(O_t, c, f"parent {tk}")["id"]
    rs = [post(O_t, c, f"reply {i}", parent=P)["id"] for i in range(3)]

    def p_in_hist():
        _ids, h = hist(O_t, c)
        return next((x for x in h.get("messages") or [] if isinstance(x, dict) and x.get("id") == P), {}), h
    pm, h = p_in_hist()
    eqv(rid, "parent reply_count 3 in history", pm.get("reply_count"), 3, h.where)
    _ids, rr = replies(O_t, P)
    eqv(rid, "each reply has reply_count 0", [x.get("reply_count") for x in rr.get("replies") or [] if isinstance(x, dict)], [0, 0, 0], rr.where)
    if avail("B30", "B32"):
        act("POST", f"/api/messages/{P}/pin", O_t, what="pin parent")
        _ids, pr = pinlist(O_t, c)
        pmsg = next((x.get("message") for x in pr.get("pins") or [] if isinstance(x, dict) and pin_id(x) == P), {}) or {}
        eqv(rid, "pins[].message reply_count 3", pmsg.get("reply_count"), 3, pr.where)
    if avail("B28"):
        _ids, s = search(O_t, f"parent {tk}")
        sm = next((x for x in s.get("results") or [] if isinstance(x, dict) and x.get("id") == P), {})
        eqv(rid, "search result reply_count 3", sm.get("reply_count"), 3, s.where)
    upto("B42")
    delmsg(O_t, rs[1])
    pm, h = p_in_hist()
    eqv(rid, "after deleting a reply, reply_count 2", pm.get("reply_count"), 2, h.where)


# B21: history = top-level, non-deleted messages, newest first by id; empty channel -> {messages: [], next_cursor: null}.
def t_B21():
    rid = "B21"
    c = mk_ch(O_t, WS, "h21")["id"]
    ms = [post(O_t, c, f"m{i}")["id"] for i in range(3)]
    ids, r = hist(O_t, c, "?limit=3")
    eqv(rid, "limit=3 gives [m3, m2, m1]", ids, ms[::-1], r.where)
    cas = [x.get("created_at") for x in r.get("messages") or [] if isinstance(x, dict)]
    ck(rid, "created_at never increases along the list", all(isinstance(a, str) and isinstance(b, str) and a >= b for a, b in zip(cas, cas[1:])), f"created_at {cas} ({r.where})")
    P = post(O_t, c, "parent")["id"]
    R = post(O_t, c, "reply", parent=P)["id"]
    ids, r = hist(O_t, c)
    ck(rid, "history has the parent but not the reply", ids is not None and P in ids and R not in ids, f"ids {short(ids)}, parent {P}, reply {R} ({r.where})")
    e = mk_ch(O_t, WS, "h21e")["id"]
    join(M_t, e)
    act("PATCH", f"/api/channels/{e}", O_t, {"topic": "t"}, what="PATCH topic")
    r = api("GET", f"/api/channels/{e}/messages", tok=O_t)
    if ex(rid, "fresh channel (join + topic change) history -> 200", r, 200, env={"messages", "next_cursor"}):
        eqv(rid, "exactly {messages: [], next_cursor: null}", r.json, {"messages": [], "next_cursor": None}, r.where)
    d = mk_ch(O_t, WS, "h21d")["id"]
    tk = tokn("dl")
    a, b, cc = (post(O_t, d, f"{x} {tk}")["id"] for x in ("A", "B", "C"))
    if avail("B30"):
        act("POST", f"/api/messages/{b}/pin", O_t, what="pin B")
    upto("B42")
    delmsg(O_t, b)
    ids, r = hist(O_t, d)
    eqv(rid, "after deleting B the history is [C, A]", ids, [cc, a], r.where)
    pg, err = pages(f"/api/channels/{d}/messages", O_t, "messages", 1)
    ck(rid, "limit=1 pages C, then A, then null", err is None and pg == [[cc], [a]], err or f"pages {pg}, expected {[[cc], [a]]} (limit=1)")
    if avail("B28"):
        sids, s = search(O_t, tk)
        ck(rid, "deleted message gone from search", s.status == 200 and sids is not None and b not in sids and set(sids) == {a, cc}, f"results {short(sids)} ({s.where})")
    if avail("B30", "B32"):
        pids, p = pinlist(O_t, d)
        ck(rid, "deleted message gone from pins", p.status == 200 and pids == [], f"pins {short(pids)} ({p.where})")


# B22: next_cursor always present: string while more items exist, else null; pages cover every item once.
def t_B22():
    rid = "B22"
    c4 = mk_ch(O_t, WS, "pg4")["id"]
    m4 = [post(O_t, c4, f"pg4 {i}")["id"] for i in range(4)]
    pg, err = pages(f"/api/channels/{c4}/messages", O_t, "messages", 2)
    ck(rid, "4 messages, limit=2: pages of 2 and 2, then null (no empty page)", err is None and [len(x) for x in pg] == [2, 2], err or f"page sizes {[len(x) for x in pg]} (/api/channels/{c4}/messages?limit=2)")
    ck(rid, "the pages visit every message once, newest first", sum(pg, []) == m4[::-1], f"pages {pg}, expected {m4[::-1]}")
    r = api("GET", f"/api/channels/{c4}/messages?limit=2", tok=O_t)
    ck(rid, "first page next_cursor is a string", isinstance(r.get("next_cursor"), str), f"next_cursor={r.get('next_cursor')!r} ({r.where})")
    c5 = mk_ch(O_t, WS, "pg5")["id"]
    m5 = [post(O_t, c5, f"pg5 {i}")["id"] for i in range(5)]
    pg, err = pages(f"/api/channels/{c5}/messages", O_t, "messages", 2)
    ck(rid, "5 messages, limit=2: pages of 2, 2, 1", err is None and [len(x) for x in pg] == [2, 2, 1], err or f"page sizes {[len(x) for x in pg]}")
    full, r = hist(O_t, c5)
    ck(rid, "pages together equal one limit=200 call", sum(pg, []) == full == m5[::-1], f"pages {pg}, limit=200 {full} ({r.where})")
    a, ra = hist(O_t, c5, "?limit=2")
    b, rb = hist(O_t, c5, "?limit=2&cursor=")
    ck(rid, "?limit=2&cursor= (empty) equals ?limit=2", rb.status == 200 and a == b, f"got {rb.status} ids {short(b)} vs {short(a)} ({rb.where})")


# B23: a cursor is an opaque string (not a bare id), valid on every node, reusable, independent of limit and new rows.
def t_B23():
    rid = "B23"
    c = mk_ch(O_t, WS, "cur23")["id"]
    m = [post(O_t, c, f"cur {i}")["id"] for i in range(5)]
    ids, r = hist(O_t, c, "?limit=2")
    eqv(rid, "page 1 is [m5, m4]", ids, [m[4], m[3]], r.where)
    cur = r.get("next_cursor")
    if not ck(rid, "cursor is a string and not a bare number", isinstance(cur, str) and not cur.strip().lstrip("-").isdigit(), f"next_cursor={cur!r} ({r.where})"):
        return
    q = f"?limit=2&cursor={quote(cur, safe='')}"
    got = [hist(O_t, c, q, node=n)[0] for n in range(3)]
    ck(rid, "page 2 identical on nodes 0, 1, 2 and equals [m3, m2]", got[0] == got[1] == got[2] == [m[2], m[1]], f"node0 {got[0]} node1 {got[1]} node2 {got[2]}, expected {[m[2], m[1]]}")
    post(O_t, c, "cur 6")
    post(O_t, c, "cur 7")
    ids, r = hist(O_t, c, q)
    eqv(rid, "after 2 new posts the cursor still gives [m3, m2]", ids, [m[2], m[1]], r.where)
    ids2, r = hist(O_t, c, q)
    eqv(rid, "the same cursor twice gives the same page", ids2, ids, r.where)
    ids3, r = hist(O_t, c, f"?limit=3&cursor={quote(cur, safe='')}")
    eqv(rid, "cursor from a limit=2 page with limit=3 gives the next 3", ids3, [m[2], m[1], m[0]], r.where)


# B24: a cursor that does not decode to that list's cursor -> 400 on messages, replies, search and pins.
def t_B24():
    rid = "B24"
    c = mk_ch(O_t, WS, "cur24")["id"]
    tk = tokn("cx")
    m = [post(O_t, c, f"cur {tk} {i}")["id"] for i in range(3)]
    _ids, r = hist(O_t, c, "?limit=1")
    good = r.get("next_cursor")
    bad = ["garbage", "!!!", "123", "MTIz", "eyJ4IjoxfQ"]
    if isinstance(good, str) and len(good) > 4:
        bad += [good[:-3], good + "x"]
    else:
        ck(rid, "setup: messages?limit=1 gives a string cursor", False, f"next_cursor={good!r} ({r.where})")
    for v in bad:
        ex(rid, f"messages cursor {short(v, 24)} -> 400", api("GET", f"/api/channels/{c}/messages?limit=1&cursor={quote(v, safe='')}", tok=O_t), 400)
    ex(rid, "replies cursor 'garbage' -> 400", api("GET", f"/api/messages/{m[0]}/replies?cursor=garbage", tok=O_t), 400)
    if avail("B32"):
        ex(rid, "pins cursor 'garbage' -> 400", api("GET", f"/api/channels/{c}/pins?cursor=garbage", tok=O_t), 400)
    if not avail("B28"):
        return
    ex(rid, "search cursor 'garbage' -> 400", api("GET", f"/api/search?q={tk}&cursor=garbage", tok=O_t), 400)
    _ids, s = search(O_t, tk, "&limit=1")
    sc = s.get("next_cursor")
    if ck(rid, "setup: search?limit=1 over 3 matches gives a string cursor", isinstance(sc, str), f"next_cursor={sc!r} ({s.where})"):
        ex(rid, "a search cursor used on messages -> 400", api("GET", f"/api/channels/{c}/messages?cursor={quote(sc, safe='')}", tok=O_t), 400)


# B25: limit omitted/empty = 50; else integer 1..200; 0, -1, 201, 1000, 'abc', '1.5', '10abc' -> 400 (no clamping).
def t_B25():
    rid = "B25"
    c = mk_ch(O_t, WS, "lim25")["id"]
    ms = [post(O_t, c, f"l{i}")["id"] for i in range(51)]
    r = api("GET", f"/api/channels/{c}/messages", tok=O_t)
    lst = r.get("messages")
    cur = r.get("next_cursor")
    ck(rid, "no limit: 50 items + string cursor", isinstance(lst, list) and len(lst) == 50 and isinstance(cur, str), f"got {r.status}, {len(lst) if isinstance(lst, list) else lst!r} items, next_cursor={short(cur)} ({r.where})")
    if isinstance(cur, str):
        r2 = api("GET", f"/api/channels/{c}/messages?cursor={quote(cur, safe='')}", tok=O_t)
        ck(rid, "next page: 1 item + null", ids_of(r2.get("messages")) == [ms[0]] and r2.json is not None and r2.get("next_cursor") is None and "next_cursor" in r2.json, f"got {r2.status} ids {short(ids_of(r2.get('messages')))} next={short(r2.get('next_cursor'))} ({r2.where})")
    ids, r = hist(O_t, c, "?limit=1")
    eqv(rid, "limit=1 gives 1 item (the newest)", ids, [ms[-1]], r.where)
    ids, r = hist(O_t, c, "?limit=200")
    ck(rid, "limit=200 returns all 51 with next_cursor null", ids == ms[::-1] and r.get("next_cursor") is None, f"{len(ids) if ids else ids} items, next={short(r.get('next_cursor'))} ({r.where})")
    ids, r = hist(O_t, c, "?limit=")
    ck(rid, "limit= (empty) -> 200 with 50 items", r.status == 200 and ids is not None and len(ids) == 50, f"got {r.status}, {len(ids) if ids else ids} items ({r.where})")
    for v in ("0", "-1", "201", "1000", "abc", "1.5", "10abc"):
        ex(rid, f"messages limit={v} -> 400", api("GET", f"/api/channels/{c}/messages?limit={v}", tok=O_t), 400)
    for v in ("0", "201"):
        ex(rid, f"replies limit={v} -> 400", api("GET", f"/api/messages/{ms[0]}/replies?limit={v}", tok=O_t), 400)
        if avail("B28"):
            ex(rid, f"search limit={v} -> 400", api("GET", f"/api/search?q=l1&limit={v}", tok=O_t), 400)
        if avail("B32"):
            ex(rid, f"pins limit={v} -> 400", api("GET", f"/api/channels/{c}/pins?limit={v}", tok=O_t), 400)


# B26: ?offset=N and ?page=N have no effect (same response as without them).
def t_B26():
    rid = "B26"
    c = mk_ch(O_t, WS, "off26")["id"]
    for i in range(5):
        post(O_t, c, f"o{i}")
    a, ra = hist(O_t, c, "?limit=2")
    for q in ("?limit=2&offset=2", "?limit=2&page=2"):
        b, rb = hist(O_t, c, q)
        same = rb.status == 200 and a == b and isinstance(rb.get("next_cursor"), str) == isinstance(ra.get("next_cursor"), str)
        ck(rid, f"{q} -> 200, same as ?limit=2", same, f"got {rb.status} ids {short(b)} vs {short(a)} ({rb.where})")


# B27: GET /api/messages/{id}/replies -> {replies, next_cursor}, oldest first, parent excluded, paged; 404/403.
def t_B27():
    rid = "B27"
    c = mk_ch(O_t, WS, "rep27")["id"]
    P = post(O_t, c, "parent")["id"]
    rs = [post(O_t, c, f"r{i}", parent=P)["id"] for i in range(3)]
    r = api("GET", f"/api/messages/{P}/replies", tok=O_t)
    if ex(rid, "GET replies -> 200 {replies, next_cursor}", r, 200, env={"replies", "next_cursor"}):
        eqv(rid, "replies oldest first [r1, r2, r3], parent excluded", ids_of(r.get("replies")), rs, r.where)
    r = api("GET", f"/api/messages/{P}/replies?limit=2", tok=O_t)
    cur = r.get("next_cursor")
    ck(rid, "limit=2: [r1, r2] + string cursor", ids_of(r.get("replies")) == rs[:2] and isinstance(cur, str), f"ids {short(ids_of(r.get('replies')))} next={short(cur)} ({r.where})")
    if isinstance(cur, str):
        q = f"/api/messages/{P}/replies?limit=2&cursor={quote(cur, safe='')}"
        r = api("GET", q, tok=O_t)
        ck(rid, "page 2: [r3] + null", ids_of(r.get("replies")) == rs[2:] and r.get("next_cursor") is None, f"ids {short(ids_of(r.get('replies')))} next={short(r.get('next_cursor'))} ({r.where})")
        r4 = post(O_t, c, "r4", parent=P)["id"]
        r = api("GET", q, tok=O_t)
        ck(rid, "a reply posted after page 1 appears on page 2: [r3, r4]", ids_of(r.get("replies")) == [rs[2], r4] and r.get("next_cursor") is None, f"ids {short(ids_of(r.get('replies')))} next={short(r.get('next_cursor'))} ({r.where})")
    r = api("GET", f"/api/messages/{rs[0]}/replies", tok=O_t)
    if ex(rid, "message without replies -> 200", r, 200):
        eqv(rid, "exactly {replies: [], next_cursor: null}", r.json, {"replies": [], "next_cursor": None}, r.where)
    ex(rid, "unknown parent -> 404", api("GET", f"/api/messages/{BIG}/replies", tok=O_t), 404)
    ex(rid, "member not in PRIV, PRIV parent -> 403", api("GET", f"/api/messages/{fixture_msg('priv').get('id')}/replies", tok=M_t), 403)
    upto("B42")
    delmsg(O_t, rs[1])
    ids, r = replies(O_t, P)
    ck(rid, "a deleted reply is excluded", ids is not None and rs[1] not in ids and rs[0] in ids, f"ids {short(ids)} ({r.where})")
    D = post(O_t, c, "deleted parent")["id"]
    delmsg(O_t, D)
    ex(rid, "deleted parent -> 404", api("GET", f"/api/messages/{D}/replies", tok=O_t), 404)


# B28: GET /api/search?q= -> {results: [MessageObj], next_cursor}: case-insensitive substring, literal %/_, replies in, deleted out.
def t_B28():
    rid = "B28"
    c = mk_ch(O_t, WS, "srch28")["id"]
    tk = tokn("sq")
    s1 = post(O_t, c, f"alpha {tk} beta")["id"]
    s2 = post(O_t, c, f"{tk.upper()} upper")["id"]
    post(O_t, c, "nothing here")
    s4 = post(O_t, c, f"re {tk}", parent=s1)["id"]
    gone = post(O_t, c, f"{tk} gone")["id"]
    delmsg(O_t, gone)
    r = api("GET", f"/api/search?q={tk}", tok=O_t)
    if ex(rid, "search -> 200 {results, next_cursor}", r, 200, env={"results", "next_cursor"}):
        eqv(rid, "results = 3 matches newest first (case-insensitive, reply in, deleted out)", ids_of(r.get("results")), [s4, s2, s1], r.where)
        bad = next((msg_err(x) for x in r.get("results") or [] if msg_err(x)), None)
        ck(rid, "each result is a plain MessageObj (12 keys)", bad is None, f"{bad} ({r.where})")
    ids, r = search(O_t, f"  {tk} ")
    eqv(rid, "q is trimmed", ids, [s4, s2, s1], r.where)
    for label, q in (("no q", "/api/search"), ("q=", "/api/search?q="), ("q=%20%20", "/api/search?q=%20%20")):
        ex(rid, f"{label} -> 400", api("GET", q, tok=O_t), 400)
    tw = tokn("wc")
    w1 = post(O_t, c, f"{tw} 50%off")["id"]
    post(O_t, c, f"{tw} 50xoff")
    w3 = post(O_t, c, f"{tw} a_c")["id"]
    post(O_t, c, f"{tw} abc")
    ids, r = search(O_t, f"{tw} 50%off")
    eqv(rid, "'%' in q matches literally", ids, [w1], r.where)
    ids, r = search(O_t, f"{tw} a_c")
    eqv(rid, "'_' in q matches literally", ids, [w3], r.where)
    t5 = tokn("pg")
    five = [post(O_t, c, f"{t5} {i}")["id"] for i in range(5)]
    r = api("GET", f"/api/search?q={t5}&limit=2", tok=O_t)
    cur = r.get("next_cursor")
    p1 = ids_of(r.get("results"))
    if ck(rid, "5 matches, limit=2: page 1 = 2 newest + string cursor", p1 == [five[4], five[3]] and isinstance(cur, str), f"ids {short(p1)} next={short(cur)} ({r.where})"):
        post(O_t, c, f"{t5} late")
        pg, err = pages(f"/api/search?q={t5}", O_t, "results", 2, cursor=cur)
        ck(rid, "pages 2, 1 follow and a later match does not appear", err is None and [len(x) for x in pg] == [2, 1] and p1 + sum(pg, []) == five[::-1], err or f"page sizes {[len(x) for x in pg]}, union {p1 + sum(pg, [])} vs {five[::-1]}")


# B29: search only accessible channels; workspace_id filters (unknown/foreign -> empty 200, non-integer -> 400).
def t_B29():
    rid = "B29"
    t1, t2, t3 = tokn("sa"), tokn("sb"), tokn("sc")
    p1 = post(O_t, PRIV["id"], f"priv {t1}")["id"]
    ids, r = search(O_t, t1)
    eqv(rid, "PRIV message found by its member (owner)", ids, [p1], r.where)
    ids, r = search(M_t, t1)
    eqv(rid, "PRIV message not found by a non-member", ids, [], r.where)
    p2 = post(O_t, PUB["id"], f"pub {t2}")["id"]
    ids, r = search(M_t, t2)
    eqv(rid, "PUB message found by a member who never joined", ids, [p2], r.where)
    r = api("GET", f"/api/search?q={t2}", tok=X_t)
    if ex(rid, "outsider search -> 200", r, 200, env={"results", "next_cursor"}):
        eqv(rid, "outsider gets no results from the workspace", r.get("results"), [], r.where)
    g1 = post(O_t, GID, f"gen {t3}")["id"]
    g2 = post(O_t, GEN2.get("id"), f"gen2 {t3}")["id"]
    ids, r = search(O_t, t3)
    ck(rid, "no filter: both workspaces", ids is not None and sorted(ids) == sorted([g1, g2]), f"ids {short(ids)}, expected {[g2, g1]} ({r.where})")
    ids, r = search(O_t, t3, f"&workspace_id={WID}")
    eqv(rid, "workspace_id=W finds only W's message", ids, [g1], r.where)
    ids, r = search(O_t, t3, f"&workspace_id={W2.get('id')}")
    eqv(rid, "workspace_id=W2 finds only W2's message", ids, [g2], r.where)
    for label, wid in (("of a foreign workspace", W2.get("id")), ("999999999", BIG)):
        r = api("GET", f"/api/search?q={t3}&workspace_id={wid}", tok=M_t)
        if ex(rid, f"member, workspace_id {label} -> 200", r, 200):
            eqv(rid, f"workspace_id {label} -> exactly {{results: [], next_cursor: null}}", r.json, {"results": [], "next_cursor": None}, r.where)
    ex(rid, "workspace_id=abc -> 400", api("GET", f"/api/search?q={t3}&workspace_id=abc", tok=M_t), 400)
    need("guest")
    ids, r = search(G_t, t2)
    eqv(rid, "guest does not find a message in a public channel they are not in", ids, [], r.where)
    ids, r = search(G_t, t3)
    eqv(rid, "guest finds the message in GEN (a channel they are in)", ids, [g1], r.where)


# ---------------------------------------------------------------- B: pins

# B30: POST /api/messages/{id}/pin -> 200 {pin:{message_id, pinned_by, pinned_at}}; idempotent (same object); 404/403.
def t_B30():
    rid = "B30"
    c = mk_ch(O_t, WS, "pin30")["id"]
    p1 = post(O_t, c, "pin me")["id"]
    r = api("POST", f"/api/messages/{p1}/pin", tok=O_t)
    first = None
    if ex(rid, "owner pins -> 200 {pin}", r, 200, env={"pin"}):
        first = r.get("pin")
        ok = isinstance(first, dict) and strict_eq(first.get("message_id"), p1) and strict_eq(first.get("pinned_by"), O.get("id")) and isinstance(first.get("pinned_at"), str) and bool(TS_RE.match(first.get("pinned_at")))
        ck(rid, "pin = {message_id, pinned_by: pinner, pinned_at}", ok, f"pin {short(first, 110)} ({r.where})")
    for label, tok in (("same user pins again", O_t), ("another member pins", M_t)):
        r = api("POST", f"/api/messages/{p1}/pin", tok=tok)
        if ex(rid, f"{label} -> 200", r, 200, env={"pin"}):
            eqv(rid, f"{label}: identical original pin object", r.get("pin"), first, r.where)
    ids, r = pinlist(O_t, c)
    eqv(rid, "pin list has exactly one entry", ids, [p1], r.where)
    ex(rid, "unknown message -> 404", api("POST", f"/api/messages/{BIG}/pin", tok=O_t), 404)
    D = post(O_t, c, "deleted")["id"]
    delmsg(O_t, D)
    ex(rid, "deleted message -> 404", api("POST", f"/api/messages/{D}/pin", tok=O_t), 404)
    ex(rid, "member not in PRIV pins a PRIV message -> 403", api("POST", f"/api/messages/{fixture_msg('priv').get('id')}/pin", tok=M_t), 403)


# B31: DELETE /api/messages/{id}/pin -> 200 exactly {"unpinned": true}, idempotent; deleted pinned message leaves the list.
def t_B31():
    rid = "B31"
    c = mk_ch(O_t, WS, "pin31")["id"]
    p1 = post(O_t, c, "pinned")["id"]
    p2 = post(O_t, c, "pinned then deleted")["id"]
    act("POST", f"/api/messages/{p1}/pin", O_t, what="pin p1")
    act("POST", f"/api/messages/{p2}/pin", O_t, what="pin p2")
    for label in ("unpin", "unpin again"):
        r = api("DELETE", f"/api/messages/{p1}/pin", tok=O_t)
        if ex(rid, f"{label} -> 200", r, 200, env={"unpinned"}):
            eqv(rid, f"{label}: body exactly {{\"unpinned\": true}}", r.json, {"unpinned": True}, r.where)
    ids, r = pinlist(O_t, c)
    eqv(rid, "unpinned message left the list", ids, [p2], r.where)
    delmsg(O_t, p2)
    ids, r = pinlist(O_t, c)
    eqv(rid, "a pinned message that is deleted leaves the list", ids, [], r.where)
    ex(rid, "unpin unknown message -> 404", api("DELETE", f"/api/messages/{BIG}/pin", tok=O_t), 404)
    ex(rid, "unpin deleted message -> 404", api("DELETE", f"/api/messages/{p2}/pin", tok=O_t), 404)
    ex(rid, "member not in PRIV unpins a PRIV message -> 403", api("DELETE", f"/api/messages/{fixture_msg('priv').get('id')}/pin", tok=M_t), 403)


# B32: GET pins -> {pins: [{message, pinned_by, pinned_at, message_id}], next_cursor}, newest pin first, paged; access per B9.
def t_B32():
    rid = "B32"
    c = mk_ch(O_t, WS, "pin32")["id"]
    m1, m2, m3 = (post(O_t, c, f"pm{i}")["id"] for i in range(3))
    r = api("GET", f"/api/channels/{c}/pins", tok=O_t)
    if ex(rid, "empty pin list -> 200", r, 200, env={"pins", "next_cursor"}):
        eqv(rid, "exactly {pins: [], next_cursor: null}", r.json, {"pins": [], "next_cursor": None}, r.where)
    act("POST", f"/api/messages/{m2}/pin", O_t, what="pin m2")
    act("POST", f"/api/messages/{m1}/pin", O_t, what="pin m1")
    ids, r = pinlist(O_t, c)
    eqv(rid, "pin m2 then m1 -> [m1, m2] (newest pin first)", ids, [m1, m2], r.where)
    it = (r.get("pins") or [None])[0] if r.get("pins") else None
    ok = isinstance(it, dict) and {"message", "pinned_by", "pinned_at", "message_id"} <= set(it) and msg_err(it.get("message")) is None and strict_eq(it.get("message_id"), m1) and strict_eq(it.get("pinned_by"), O.get("id"))
    ck(rid, "item = {message: full MessageObj, pinned_by, pinned_at, message_id}", ok, f"item keys {sorted(it) if isinstance(it, dict) else it!r}; message: {msg_err(it.get('message')) if isinstance(it, dict) else '-'} ({r.where})")
    act("POST", f"/api/messages/{m2}/pin", O_t, what="re-pin m2")
    ids, r = pinlist(O_t, c)
    eqv(rid, "a repeated pin does not move the item", ids, [m1, m2], r.where)
    act("DELETE", f"/api/messages/{m2}/pin", O_t, what="unpin m2")
    act("POST", f"/api/messages/{m2}/pin", O_t, what="pin m2 again")
    ids, r = pinlist(O_t, c)
    eqv(rid, "unpin + pin moves the item to the top", ids, [m2, m1], r.where)
    act("POST", f"/api/messages/{m3}/pin", O_t, what="pin m3")
    pg, err = pages(f"/api/channels/{c}/pins", O_t, "pins", 2, idf=pin_id)
    ck(rid, "3 pins, limit=2: pages [m3, m2] + cursor, then [m1] + null", err is None and pg == [[m3, m2], [m1]], err or f"pages {pg}, expected {[[m3, m2], [m1]]}")
    for label, tok, st in (("member not in PRIV", M_t, 403), ("outsider", X_t, 403), ("owner (member)", O_t, 200)):
        ex(rid, f"PRIV pins as {label} -> {st}", api("GET", f"/api/channels/{PRIV['id']}/pins", tok=tok), st)
    ex(rid, "PUB pins as a member who never joined -> 200", api("GET", f"/api/channels/{PUB['id']}/pins", tok=M_t), 200, env={"pins", "next_cursor"})


# ---------------------------------------------------------------- B: mentions

def ment(rid, label, tok, cid, body, want, parent=None, as_set=False):
    """Post `body`; assert 201 and mentions == want (list; as_set compares sets + length)."""
    b = {"body": body}
    if parent is not None:
        b["parent_id"] = parent
    r = api("POST", f"/api/channels/{cid}/messages", b, tok=tok)
    if not ex(rid, f"post {label} -> 201", r, 201, env={"message"}):
        return None
    got = r.get("message", "mentions")
    if as_set:
        ok = isinstance(got, list) and len(got) == len(want) and sorted(got, key=str) == sorted(want, key=str)
        ck(rid, f"{label}: mentions == set {sorted(want)}", ok, f"got {short(got)} ({r.where})")
    else:
        eqv(rid, f"{label}: mentions == {want}", got, want, r.where)
    return r.get("message")


# B33: tokens = captures of (?<![\w@])@([A-Za-z0-9_]+)(?![\w@]) on body; exact, case-sensitive; unknown names skipped.
def t_B33():
    rid = "B33"
    mu, mid = M.get("username"), M.get("id")
    for label, body in (("'@M,'", f"@{mu},"), ("'(@M)'", f"(@{mu})"), ("'@M.'", f"@{mu}."), ("\"@M's\"", f"@{mu}'s"), ("'x\\n@M'", f"x\n@{mu}")):
        ment(rid, label, O_t, GID, body, [mid])
    for label, body in (("'foo@M'", f"foo@{mu}"), ("'mail carol@M.com'", f"mail carol@{mu}.com"), ("'M@example.com'", f"{mu}@example.com"),
                        ("'@M@example.com'", f"@{mu}@example.com"), ("'@Mzz'", f"@{mu}zz"), ("'@nosuchuser123 hi'", "@nosuchuser123 hi"),
                        ("'@<M uppercased>'", f"@{mu.upper()}")):
        ment(rid, label, O_t, GID, body, [])


# B34: mentions = resolved users who are members of the channel's workspace (channel membership not needed); fixed at post time.
def t_B34():
    rid = "B34"
    mu, mid = M.get("username"), M.get("id")
    m = ment(rid, "'hello @M'", O_t, GID, f"hello @{mu}", [mid])
    if m:
        ids, r = hist(O_t, GID)
        hm = next((x for x in r.get("messages") or [] if isinstance(x, dict) and x.get("id") == m.get("id")), {})
        eqv(rid, "history item has the same mentions", hm.get("mentions"), [mid], r.where)
    C_t, C = reg("late")
    first = ment(rid, "'@C' while C is not in the workspace", O_t, GID, f"@{C.get('username')} hi", [])
    ment(rid, "'@X' (registered outsider)", O_t, GID, f"@{X.get('username')} hi", [])
    join(C_t, GID)
    ment(rid, "'@C' after C joined", O_t, GID, f"@{C.get('username')} again", [C.get("id")])
    if first:
        _ids, r = hist(O_t, GID)
        hm = next((x for x in r.get("messages") or [] if isinstance(x, dict) and x.get("id") == first.get("id")), {})
        eqv(rid, "the earlier message keeps [] after C joined", hm.get("mentions"), [], r.where)
    need("guest")
    ment(rid, "'@G' (a guest of the workspace: any role counts)", O_t, GID, f"@{G.get('username')} hi", [G.get("id")])
    side = mk_ch(O_t, WS, "side34")["id"]
    ment(rid, "'@M' in #side (M not in it)", O_t, side, f"@{mu} look", [mid])
    P = post(O_t, GID, "thread parent")["id"]
    rm = ment(rid, "reply '@M'", O_t, GID, f"@{mu}", [mid], parent=P)
    if rm:
        _ids, r = replies(O_t, P)
        it = next((x for x in r.get("replies") or [] if isinstance(x, dict) and x.get("id") == rm.get("id")), {})
        eqv(rid, "replies item has the mentions", it.get("mentions"), [mid], r.where)
    x = post(O_t, GID, "x")
    r = api("PATCH", f"/api/messages/{x.get('id')}", {"body": f"x @{mu}"}, tok=O_t)
    if ex(rid, "edit 'x' -> 'x @M' -> 200", r, 200, env={"message"}):
        eqv(rid, "edit recomputes mentions", r.get("message", "mentions"), [mid], r.where)


# B35: the author never mentions themself; ids deduped, first-appearance order.
def t_B35():
    rid = "B35"
    ou, mu, nu = O.get("username"), M.get("username"), N.get("username")
    ment(rid, "'@<author>'", O_t, GID, f"@{ou}", [])
    ment(rid, "'@<author> @M'", O_t, GID, f"@{ou} @{mu}", [M.get("id")])
    ment(rid, "'@M hi @M'", O_t, GID, f"@{mu} hi @{mu}", [M.get("id")])
    ment(rid, "'@N @M' (first-appearance order, N.id > M.id)", O_t, GID, f"@{nu} @{mu}", [N.get("id"), M.get("id")])


# B36: '@channel' = every current channel member except the author; deduped with @username; '@channels'/'@Channel' are names.
def t_B36():
    rid = "B36"
    c = mk_ch(O_t, WS, "c36")["id"]
    join(M_t, c)
    join(N_t, c)
    mid, nid = M.get("id"), N.get("id")
    ment(rid, "'@channel heads up' (members O-author, M, N)", O_t, c, "@channel heads up", [mid, nid], as_set=True)
    ment(rid, "'@channel @M'", O_t, c, f"@channel @{M.get('username')}", [mid, nid], as_set=True)
    for label, body in (("'x@channel'", "x@channel"), ("'@channels'", "@channels"), ("'@Channel'", "@Channel")):
        ment(rid, label, O_t, c, body, [])
    ment(rid, "'@channel' by member M", M_t, c, "@channel", [O.get("id"), nid], as_set=True)


# ---------------------------------------------------------------- B: edit/delete and reactions (REST side only)

# B42 (REST side): PATCH by author -> 200 {message}; non-author 403; deleted 409; empty 400. DELETE author/owner -> 200 {deleted:true}.
def t_B42():
    rid = "B42"
    c = mk_ch(O_t, WS, "ed42")["id"]
    join(M_t, c)
    e1 = post(O_t, c, "orig")["id"]
    r = api("PATCH", f"/api/messages/{e1}", {"body": f"edited @{M.get('username')}"}, tok=O_t)
    if ex(rid, "author edits -> 200 {message}", r, 200, env={"message"}):
        m = r.get("message") or {}
        ck(rid, "edit: new body, edited_at set", m.get("body") == f"edited @{M.get('username')}" and isinstance(m.get("edited_at"), str),
           f"message {short(m, 110)} ({r.where})")
        if avail("B34"):
            ck(rid, "edit: mentions recomputed from the new body", m.get("mentions") == [M.get("id")], f"message {short(m, 110)} ({r.where})")
    ex(rid, "non-author edits -> 403", api("PATCH", f"/api/messages/{e1}", {"body": "hack"}, tok=M_t), 403)
    for label, b in (("''", {"body": ""}), ("'   '", {"body": "   "}), ("missing", {})):
        ex(rid, f"edit body {label} -> 400", api("PATCH", f"/api/messages/{e1}", b, tok=O_t), 400)
    ex(rid, "edit unknown message -> 404", api("PATCH", f"/api/messages/{BIG}", {"body": "x"}, tok=O_t), 404)
    e2 = post(M_t, c, "by member")["id"]
    r = api("DELETE", f"/api/messages/{e2}", tok=O_t)
    if ex(rid, "workspace owner deletes another's message -> 200", r, 200, env={"deleted"}):
        eqv(rid, "delete body exactly {\"deleted\": true}", r.json, {"deleted": True}, r.where)
    ex(rid, "author edits a deleted message -> 409", api("PATCH", f"/api/messages/{e2}", {"body": "late"}, tok=M_t), 409)
    e3 = post(M_t, c, "by member 2")["id"]
    ex(rid, "non-author non-owner deletes -> 403", api("DELETE", f"/api/messages/{e3}", tok=N_t), 403)
    for label in ("author deletes", "delete again (idempotent)"):
        r = api("DELETE", f"/api/messages/{e3}", tok=M_t)
        if ex(rid, f"{label} -> 200", r, 200, env={"deleted"}):
            eqv(rid, f"{label}: {{\"deleted\": true}}", r.json, {"deleted": True}, r.where)
    ex(rid, "delete unknown message -> 404", api("DELETE", f"/api/messages/{BIG}", tok=O_t), 404)
    ids, r = hist(O_t, c)
    ck(rid, "deleted messages gone from history, edited one kept", ids is not None and e2 not in ids and e3 not in ids and e1 in ids, f"ids {short(ids)} ({r.where})")


# B43 (REST side): POST reactions {emoji} -> 200 {reactions}, idempotent per (user, emoji); DELETE -> 200 {reactions}; '' -> 400.
def t_B43():
    rid = "B43"
    c = mk_ch(O_t, WS, "re43")["id"]
    join(M_t, c)
    mid = post(O_t, c, "react to me")["id"]
    p = f"/api/messages/{mid}/reactions"
    oid, uid = O.get("id"), M.get("id")
    for label in ("react thumbsup", "react thumbsup again (idempotent)"):
        r = api("POST", p, {"emoji": "thumbsup"}, tok=O_t)
        if ex(rid, f"{label} -> 200 {{reactions}}", r, 200, env={"reactions"}):
            eqv(rid, f"{label}: [{{thumbsup, 1, [O]}}]", r.get("reactions"), [{"emoji": "thumbsup", "count": 1, "user_ids": [oid]}], r.where)
    r = api("POST", p, {"emoji": "thumbsup"}, tok=M_t)
    if ex(rid, "second user reacts -> 200", r, 200, env={"reactions"}):
        e = (r.get("reactions") or [{}])[0] if r.get("reactions") else {}
        ck(rid, "count 2, user_ids {O, M}", isinstance(e, dict) and e.get("count") == 2 and sorted(e.get("user_ids") or []) == sorted([oid, uid]), f"reactions {short(r.get('reactions'), 100)} ({r.where})")
    for label in ("unreact", "unreact again (idempotent)"):
        r = api("DELETE", f"{p}/thumbsup", tok=O_t)
        if ex(rid, f"{label} -> 200 {{reactions}}", r, 200, env={"reactions"}):
            eqv(rid, f"{label}: [{{thumbsup, 1, [M]}}]", r.get("reactions"), [{"emoji": "thumbsup", "count": 1, "user_ids": [uid]}], r.where)
    r = api("DELETE", f"{p}/thumbsup", tok=M_t)
    if ex(rid, "last user unreacts -> 200", r, 200, env={"reactions"}):
        eqv(rid, "no reactions left -> []", r.get("reactions"), [], r.where)
    for label, b in (("emoji ''", {"emoji": ""}), ("emoji missing", {}), ("emoji 5", {"emoji": 5})):
        ex(rid, f"{label} -> 400", api("POST", p, b, tok=O_t), 400)
    om = post(O_t, GID, "reaction order")["id"]
    api("POST", f"/api/messages/{om}/reactions", {"emoji": "eyes"}, tok=N_t)
    r = api("POST", f"/api/messages/{om}/reactions", {"emoji": "eyes"}, tok=M_t)
    if ex(rid, "N then M react 'eyes' -> 200", r, 200, env={"reactions"}):
        eqv(rid, "user_ids in the order the reactions were added (N.id > M.id)", r.get("reactions"),
            [{"emoji": "eyes", "count": 2, "user_ids": [N.get("id"), M.get("id")]}], r.where)
    ex(rid, "react to unknown message -> 404", api("POST", f"/api/messages/{BIG}/reactions", {"emoji": "x"}, tok=O_t), 404)
    ex(rid, "member not in PRIV reacts to a PRIV message -> 403", api("POST", f"/api/messages/{fixture_msg('priv').get('id')}/reactions", {"emoji": "x"}, tok=M_t), 403)


# ---------------------------------------------------------------- B: read state

def mc(want):
    """mention_count is asserted only when mentions exist (B34 in CHECK_SCOPE); the basics scope drops it."""
    return want if avail("B34") else {k: v for k, v in want.items() if k != "mention_count"}


def rs_is(rid, desc, tok, cid, want, node=0):
    """GET read as tok and compare a subset {key: value} of read_state (strict types)."""
    want = mc(want)
    s, r = rstate(tok, cid, node)
    got = {k: s.get(k) for k in want}
    return eqv(rid, desc, got, want, r.where)


# B51: GET /api/channels/{id}/read -> {read_state:{channel_id, last_read_event_id, unread_count, mention_count}} (4 int keys).
def t_B51():
    rid = "B51"
    c = mk_ch(M_t, WS, "rs51")["id"]
    r = api("GET", f"/api/channels/{c}/read", tok=M_t)
    if ex(rid, "GET read on a fresh channel -> 200 {read_state}", r, 200, env={"read_state"}):
        eqv(rid, "fresh read_state is exactly {channel_id, 0, 0, 0}", r.get("read_state"), {"channel_id": c, "last_read_event_id": 0, "unread_count": 0, "mention_count": 0}, r.where)
    join(N_t, c)
    s, r = rstate(N_t, c)
    eqv(rid, "joiner: last_read_event_id 0 and nothing unread (join is not a message)", s, {"channel_id": c, "last_read_event_id": 0, "unread_count": 0, "mention_count": 0}, r.where)
    post(N_t, c, "one")
    s, r = rstate(M_t, c)
    ok = set(s) == set(RS_KEYS) and all(type(s[k]) is int and s[k] >= 0 for k in RS_KEYS) and s.get("unread_count") == 1
    ck(rid, "after 1 post: exactly 4 int keys >= 0, unread_count 1", ok, f"read_state {short(s, 120)} ({r.where})")
    ex(rid, "unknown channel -> 404", api("GET", f"/api/channels/{BIG}/read", tok=M_t), 404)
    ex(rid, "member not in PRIV -> 403", api("GET", f"/api/channels/{PRIV['id']}/read", tok=M_t), 403)
    ex(rid, "outsider on GEN -> 403", api("GET", f"/api/channels/{GID}/read", tok=X_t), 403)
    archive(O_t, c)
    ex(rid, "archived channel -> 200", api("GET", f"/api/channels/{c}/read", tok=M_t), 200, env={"read_state"})


# B52: unread_count = non-deleted messages (any author, replies too) with event_id > cursor; other events never count.
def t_B52():
    rid = "B52"
    c = mk_ch(O_t, WS, "rs52")["id"]           # creation: no event
    join(M_t, c)                                # e1 member.joined
    ms = [post(O_t, c, f"u{i}")["id"] for i in range(3)]   # e2..e4
    rs_is(rid, "reader: 3 posts after the join -> unread_count 3", M_t, c, {"unread_count": 3})
    rs_is(rid, "author: own posts count too -> unread_count 3", O_t, c, {"unread_count": 3})
    r = rpost(M_t, c, 4)
    if ex(rid, "POST read 4 (head: join=e1, posts=e2..e4) -> 200", r, 200, env={"read_state"}):
        eqv(rid, "after POST read 4: unread_count 0", r.get("read_state", "unread_count"), 0, r.where)
    if avail("B42"):
        act("PATCH", f"/api/messages/{ms[0]}", O_t, {"body": "u0 edited"}, what="edit")    # e5
        rs_is(rid, "an edit does not make a message unread (still 0)", M_t, c, {"unread_count": 0})
    post(O_t, c, "reply", parent=ms[1])                                                    # e6
    rs_is(rid, "a reply counts as unread (1)", M_t, c, {"unread_count": 1})
    x = post(O_t, c, f"@{M.get('username')} ping")["id"]                                   # e7
    rs_is(rid, "a new post (mentioning the reader): unread 2, mention 1", M_t, c, {"unread_count": 2, "mention_count": 1})
    unread = 2
    if avail("B42"):
        delmsg(O_t, x)                                                                     # e8
        rs_is(rid, "deleting it removes it from both counts (1, 0)", M_t, c, {"unread_count": 1, "mention_count": 0})
        unread = 1
    if avail("B43"):
        act("POST", f"/api/messages/{ms[2]}/reactions", O_t, {"emoji": "eyes"}, what="react")  # e9
    join(N_t, c)                                                                           # e10
    act("PATCH", f"/api/channels/{c}", O_t, {"topic": "t"}, what="topic")                  # e11
    rs_is(rid, f"reaction, join and topic change never count (still {unread})", M_t, c, {"unread_count": unread})


# B53: mention_count = non-deleted messages after the cursor whose mentions include the caller; self never counts.
def t_B53():
    rid = "B53"
    c = mk_ch(M_t, WS, "rs53")["id"]            # reader M is the creator; no event
    join(N_t, c)                                # e1; N is the author
    mu, nu = M.get("username"), N.get("username")
    first = post(N_t, c, f"@{mu} one")["id"]    # e2
    post(N_t, c, "x")                           # e3
    post(N_t, c, f"@{mu} @{mu} two")            # e4
    rs_is(rid, "'@M', 'x', '@M @M' -> reader (unread 3, mention 2)", M_t, c, {"unread_count": 3, "mention_count": 2})
    rs_is(rid, "author's mention_count 0", N_t, c, {"mention_count": 0})
    post(N_t, c, f"@{nu} self")                 # e5
    post(N_t, c, "@channel all")                # e6
    rs_is(rid, "author's '@self' and '@channel' never count for the author", N_t, c, {"mention_count": 0})
    rs_is(rid, "'@channel' counts once for the reader (unread 5, mention 3)", M_t, c, {"unread_count": 5, "mention_count": 3})
    delmsg(N_t, first)                          # e7
    rs_is(rid, "deleting a message that mentioned the reader -> (4, 2)", M_t, c, {"unread_count": 4, "mention_count": 2})


# B54: POST read sets cursor = max(old, N) (no clamp), returns 200 {read_state}; per (user, channel).
def t_B54():
    rid = "B54"
    c = mk_ch(M_t, WS, "rs54")["id"]
    other = mk_ch(M_t, WS, "rs54b")["id"]
    post(M_t, other, "elsewhere")
    so, _r = rstate(M_t, other)
    join(N_t, c)                                    # e1
    mu = M.get("username")
    post(N_t, c, "p1")                              # e2
    post(N_t, c, "p2")                              # e3
    post(N_t, c, f"@{mu} p3")                       # e4 (only e4 mentions M)

    def rp(n, desc, want):
        want = mc(want)
        r = rpost(M_t, c, n)
        if ex(rid, f"POST read {n} -> 200 {{read_state}}", r, 200, env={"read_state"}):
            s = r.get("read_state") or {}
            eqv(rid, desc, {k: s.get(k) for k in want}, want, r.where)
    rp(3, "read 3 (e1 = member.joined, e2-e4 = 3 posts): (last 3, unread 1, mention 1)", {"last_read_event_id": 3, "unread_count": 1, "mention_count": 1})
    rp(2, "POST 2 after 3 keeps 3 (never backwards)", {"last_read_event_id": 3, "unread_count": 1, "mention_count": 1})
    rs_is(rid, "GET after the lower POST still shows 3", M_t, c, {"last_read_event_id": 3})
    rp(0, "POST 0 keeps 3", {"last_read_event_id": 3})
    rp(4, "POST head (4): unread 0, mention 0", {"last_read_event_id": 4, "unread_count": 0, "mention_count": 0})
    post(N_t, c, f"@{mu} again")                    # e5
    rs_is(rid, "a new message mentioning the reader -> (1, 1)", M_t, c, {"unread_count": 1, "mention_count": 1})
    rp(105, "POST head+100 stored as given (no clamp), counts 0", {"last_read_event_id": 105, "unread_count": 0, "mention_count": 0})
    rs_is(rid, "GET shows 105", M_t, c, {"last_read_event_id": 105})
    rs_is(rid, "another user's cursor on the channel is unchanged (0)", N_t, c, {"last_read_event_id": 0})
    s2, r = rstate(M_t, other)
    eqv(rid, "the reader's state on another channel is unchanged", s2, so, r.where)


# B55: last_read_event_id must be an int >= 0 (not bool/str/float/null); else 400. 0 is valid.
def t_B55():
    rid = "B55"
    c = mk_ch(M_t, WS, "rs55")["id"]
    p = f"/api/channels/{c}/read"
    for label, b in (("missing", {}), ("null", {"last_read_event_id": None}), ("'5'", {"last_read_event_id": "5"}), ("'abc'", {"last_read_event_id": "abc"}),
                     ("1.5", {"last_read_event_id": 1.5}), ("true", {"last_read_event_id": True}), ("-1", {"last_read_event_id": -1})):
        ex(rid, f"last_read_event_id {label} -> 400", api("POST", p, b, tok=M_t), 400)
    ex(rid, "no request body -> 400 (field missing)", api("POST", p, tok=M_t), 400)
    r = api("POST", p, {"last_read_event_id": 0}, tok=M_t)
    if ex(rid, "last_read_event_id 0 -> 200", r, 200, env={"read_state"}):
        eqv(rid, "cursor 0", r.get("read_state", "last_read_event_id"), 0, r.where)


# B56: detail read_state = list, one entry per listed channel in the same order, each equal to GET /read; live.
def t_B56():
    rid = "B56"
    c = mk_ch(O_t, WS, "rs56")["id"]
    post(O_t, c, "a")                           # e1
    post(O_t, c, "b")                           # e2
    r = detail(M_t, WS)
    if not ex(rid, "member GET detail -> 200", r, 200, env=dkeys(), has=DETAIL_MIN):
        return
    chs, rs = r.get("channels") or [], r.get("read_state")
    if not ck(rid, "read_state is a list with one entry per channel", isinstance(rs, list) and len(rs) == len(chs), f"read_state {type(rs).__name__} with {len(rs) if isinstance(rs, (list, dict)) else '-'} entries for {len(chs)} channels ({r.where})"):
        return
    ck(rid, "entries in the same order as channels", [e.get("channel_id") if isinstance(e, dict) else None for e in rs] == det_ids(r), f"read_state channel_ids {short([e.get('channel_id') if isinstance(e, dict) else None for e in rs], 60)} vs channels {short(det_ids(r), 60)} ({r.where})")
    bad = None
    for e, ch in list(zip(rs, chs))[-30:]:
        g, gr = rstate(M_t, ch.get("id") if isinstance(ch, dict) else None)
        if not strict_eq(g, e):
            bad = (ch.get("id") if isinstance(ch, dict) else None, e, g, gr.status)
            break
    ck(rid, "each entry equals GET /api/channels/{id}/read", bad is None, f"channel {bad[0]}: detail entry vs GET /read ({bad[3]}): {diff_str(bad[1], bad[2])}" if bad else "")
    ent = next((e for e in rs if isinstance(e, dict) and e.get("channel_id") == c), None)
    eqv(rid, "entry of a channel with 2 messages", ent, {"channel_id": c, "last_read_event_id": 0, "unread_count": 2, "mention_count": 0}, r.where)
    rpost(M_t, c, 2)
    r = detail(M_t, WS)
    ent = next((e for e in r.get("read_state") or [] if isinstance(e, dict) and e.get("channel_id") == c), None)
    eqv(rid, "after POST read 2 the entry is live (last 2, unread 0)", ent, {"channel_id": c, "last_read_event_id": 2, "unread_count": 0, "mention_count": 0}, r.where)
    archive(O_t, c)
    r = detail(M_t, WS, "?include_archived=1")
    if ex(rid, "member GET detail?include_archived=1 -> 200", r, 200, env=dkeys(), has=DETAIL_MIN):
        rsi = [e.get("channel_id") if isinstance(e, dict) else None for e in r.get("read_state") or []]
        ck(rid, "include_archived=1: read_state has an entry for every listed channel (archived too), same order",
           c in det_ids(r) and rsi == det_ids(r), f"archived channel {c} listed: {c in det_ids(r)}; read_state ids {short(rsi[-5:], 50)} vs channels {short(det_ids(r)[-5:], 50)} ({r.where})")
    need("guest")
    r = detail(G_t, WS)
    if ex(rid, "guest GET detail -> 200", r, 200, env=dkeys(), has=DETAIL_MIN):
        chs, rs = r.get("channels") or [], r.get("read_state")
        ok = isinstance(rs, list) and len(rs) == len(chs) and all(isinstance(e, dict) and set(e) == set(RS_KEYS) for e in rs)
        ck(rid, "guest: an entry (4 keys) for every listed channel, incl. ones they cannot open", ok, f"{len(rs) if isinstance(rs, list) else rs!r} entries for {len(chs)} channels ({r.where})")


# B57 (optional): body '/invite @user' in a private channel -> 201 {message: null, invited_user, channel}; then the user can join.
def t_B57():
    rid = "B57"
    p = mk_ch(O_t, WS, "pinv57", private=True)["id"]
    ex(rid, "member joins the private channel before /invite -> 403", api("POST", f"/api/channels/{p}/join", tok=M_t), 403)
    r = api("POST", f"/api/channels/{p}/messages", {"body": f"/invite @{M.get('username')}"}, tok=O_t)
    if r.status == 201 and isinstance(r.json, dict) and "invited_user" in r.json:
        ck(rid, "/invite -> 201 {message: null, invited_user: M, channel}", r.get("message") is None and "message" in r.json and r.get("invited_user", "id") == M.get("id") and r.get("channel", "id") == p,
           f"body {r.text[:100]} ({r.where})")
        ex(rid, "invited user joins -> 200", api("POST", f"/api/channels/{p}/join", tok=M_t), 200)
        ck(rid, "channel now in the invited user's detail", det_ch(detail(M_t, WS), p) is not None, f"{p} not listed (GET /api/workspaces/{WS})")
        ex(rid, "invited user reads the channel -> 200", api("GET", f"/api/channels/{p}/messages", tok=M_t), 200)
        ex(rid, "/invite of a non-workspace user -> 400", api("POST", f"/api/channels/{p}/messages", {"body": f"/invite @{X.get('username')}"}, tok=O_t), 400)
    elif r.status == 201 and r.get("message", "body") == f"/invite @{M.get('username')}" and not BASICS:
        ck(rid, "optional /invite not built: stored as a literal message (allowed)", True)
    elif BASICS:
        ck(rid, "/invite @user in a private channel -> 201 {message: null, invited_user, channel}", False, f"got {r.status} {r.text[:80]} ({r.where})")
    else:
        ck(rid, "/invite -> 201 (implemented, or stored literally when not built)", False, f"got {r.status} {r.text[:80]} ({r.where})")
    if BASICS:   # basics-2.md: /invite works in every channel the caller may post in, public ones too
        c = mk_ch(O_t, WS, "binv57")["id"]
        r = api("POST", f"/api/channels/{c}/messages", {"body": f"/invite @{N.get('username')}"}, tok=O_t)
        if ex(rid, "/invite @user in a public channel -> 201 {message: null, invited_user, channel}", r, 201, env={"message", "invited_user", "channel"}):
            ck(rid, "public /invite: message null, invited_user is the user", r.get("message") is None and r.get("invited_user", "id") == N.get("id"), f"body {r.text[:100]} ({r.where})")
            mem = api("GET", f"/api/channels/{c}/members", tok=O_t)
            ck(rid, "public /invite: the user is now a channel member", N.get("id") in [u.get("id") for u in mem.get("members") or [] if isinstance(u, dict)],
               f"members {short(mem.get('members'), 80)} ({mem.where})")
        ex(rid, "/invite of an unknown username -> 400", api("POST", f"/api/channels/{c}/messages", {"body": f"/invite @nobody_{tokn()}"}, tok=O_t), 400)


# ---------------------------------------------------------------- run

for _rid, _fn in (("R1", t_R1), ("R2", t_R2), ("R3", t_R3), ("R4", t_R4), ("R5", t_R5), ("R6", t_R6), ("R7", t_R7), ("R8", t_R8),
                  ("R9", t_R9), ("R10", t_R10), ("R11", t_R11), ("B1", t_B1), ("B2", t_B2), ("B3", t_B3), ("B4", t_B4), ("B5", t_B5),
                  ("B6", t_B6), ("B7", t_B7), ("B8", t_B8), ("B9", t_B9), ("B10", t_B10), ("B11", t_B11), ("B12", t_B12), ("B13", t_B13),
                  ("B14", t_B14), ("B15", t_B15), ("B16", t_B16), ("B17", t_B17), ("B18", t_B18), ("B19", t_B19), ("B20", t_B20),
                  ("B21", t_B21), ("B22", t_B22), ("B23", t_B23), ("B24", t_B24), ("B25", t_B25), ("B26", t_B26), ("B27", t_B27),
                  ("B28", t_B28), ("B29", t_B29), ("B30", t_B30), ("B31", t_B31), ("B32", t_B32), ("B33", t_B33), ("B34", t_B34),
                  ("B35", t_B35), ("B36", t_B36), ("B42", t_B42), ("B43", t_B43), ("B51", t_B51), ("B52", t_B52), ("B53", t_B53),
                  ("B54", t_B54), ("B55", t_B55), ("B56", t_B56), ("B57", t_B57)):
    block(_rid, _fn)

# Cross-cutting rules over every response this run received.
for _rid, _what in (("R1", "every /api response is a JSON object (application/json); 4xx bodies carry 'error'"),
                    ("R3", "no success answered with the wrong 2xx (201 vs 200, 204)"),
                    ("R4", "no 422 or 5xx anywhere"),
                    ("R6", "every 2xx body has exactly its endpoint's top-level keys"),
                    ("R7", "every *_at value is null or YYYY-MM-DDTHH:MM:SS.mmmZ"),
                    ("R8", "every id / *_id / user_ids / mentions value is a JSON int"),
                    ("R10", "every message author is a full UserObj"),
                    ("R11", "every channel object is a full ChannelObj")):
    if not rep.want(_rid):
        continue
    _msgs, _n = list(GLOB[_rid]), GCOUNT[_rid]
    if _rid == "R1":
        _nj = nonjson_responses()
        if _nj:
            _msgs.insert(0, f"non-JSON response: {_nj[0]}")
            _n += len(_nj)
    ck(_rid, f"all responses: {_what}", _n == 0, (_msgs[0] if _msgs else "") + (f" [+{_n - 1} more]" if _n > 1 else ""))

if SUPPRESSED:
    _h = f"HINT {sum(SUPPRESSED.values())} more failed assertions hidden; see them with: -v --rules " + ",".join(SUPPRESSED)
    print(_h if len(_h) <= 200 else _h[:197] + "...", flush=True)
rep.finish()

#!/usr/bin/env python3
"""Component C checks (features built on messages): reactions, DMs, files, slash commands, user groups and
group/@here/@channel mentions with mention_count, profiles and user.updated.

usage: bash check_features_<k>.sh [-v] [--rules "C1-C7,R*"]
Covers C1-C33 and, on the C endpoints, R1 (JSON error bodies), R2 (401 without a valid token) and R8 (int ids).
CHECK_SCOPE (staged checks): rule ids whose endpoints exist so far; R route probes outside it are not sent.
Default output: the first FAIL line of each failing rule + SKIP lines + RESULT.
"""
import os, sys
_D = os.path.dirname(os.path.abspath(__file__))  # common/ is ../common, or ../../common when packaged as /spec/<c>/checks
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
from lib import *  # noqa: F401,F403
import re
import secrets
import time
from urllib.parse import quote

RULES = [
    ("R1", "JSON error bodies on C routes"),
    ("R2", "missing/invalid bearer token on C routes -> 401"),
    ("R8", "integer ids on C resources"),
    ("C1", "reactions list shape and order"),
    ("C2", "POST reaction: 200 even on first insert, idempotent, errors"),
    ("C3", "DELETE reaction removes only the caller's"),
    ("C4", "reaction.added / reaction.removed events"),
    ("C5", "POST /api/dms -> 200 {channel_id}, validation"),
    ("C6", "one DM channel per pair, both directions"),
    ("C7", "DM channel object and access"),
    ("C8", "upload -> 201 {file}, FileObj"),
    ("C9", "10 MiB limit -> 413"),
    ("C10", "bad upload -> 400"),
    ("C11", "GET file metadata"),
    ("C12", "download: bytes, Content-Type, Content-Disposition"),
    ("C13", "file_ids on messages"),
    ("C14", "slash command parsing, unknown -> 400, //literal"),
    ("C15", "/me"),
    ("C16", "/shrug"),
    ("C17", "side-effect commands: 201 {message: null, channel}"),
    ("C18", "/topic"),
    ("C19", "/invite @user"),
    ("C20", "/archive and /unarchive"),
    ("C21", "GroupObj shape"),
    ("C22", "GET groups"),
    ("C23", "POST groups: permission and validation"),
    ("C24", "PATCH group"),
    ("C25", "DELETE group: idempotent"),
    ("C26", "mention tokens: @group, @channel, @here, @username"),
    ("C27", "@here = members with an open WebSocket"),
    ("C28", "mentions merged: no author, deduped, ordered"),
    ("C29", "mention_count: once per message, never one's own"),
    ("C30", "GET /api/users/{id}"),
    ("C31", "PATCH /api/users/me persists any subset"),
    ("C32", "profile validation -> 400"),
    ("C33", "user.updated to every socket on every node"),
]
rep = Reporter("features", rules=RULES)
_SCOPE = parse_rule_spec(os.environ.get("CHECK_SCOPE", ""))

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
USER_KEYS = {"id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji"}
FILE_KEYS = {"id", "uploader_id", "filename", "content_type", "size", "created_at"}
GROUP_KEYS = {"id", "handle", "name", "member_user_ids"}
SHRUG = "¯\\_(ツ)_/¯"
MIB = 1024 * 1024
BIG = 999999999


def avail(*rids):
    return _SCOPE is None or all(_SCOPE(r) for r in rids)

# ---------------------------------------------------------------- reporting helpers


FAILN = {}


def ck(rid, desc, cond, detail=""):
    """PASS/FAIL one assertion; default mode prints only the first FAIL of each rule."""
    if not rep.selected(rid):
        return bool(cond)
    if cond:
        rep.ok(rid, desc)
        return True
    n = FAILN.get(rid, 0)
    FAILN[rid] = n + 1
    if n == 0 or rep.verbose:
        rep.fail(rid, desc, detail)
    return False


GLOB = {"R1": [], "R8": []}
GCOUNT = {"R1": 0, "R8": 0}


def note(rid, msg):
    GCOUNT[rid] += 1
    if len(GLOB[rid]) < 2:
        GLOB[rid].append(msg)


def short(v, n=60):
    s = repr(v)
    return s if len(s) <= n else s[: n - 3] + "..."


def strict_eq(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(strict_eq(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(strict_eq(x, y) for x, y in zip(a, b))
    return a == b


def eqv(rid, desc, got, want, where):
    return ck(rid, desc, strict_eq(got, want), f"expected {short(want, 90)}, got {short(got, 90)} ({where})")


def walk(o, where, depth=0):
    """R8 on every JSON body: id / *_id fields and id lists are ints."""
    if depth > 8:
        return
    if isinstance(o, dict):
        for k, v in o.items():
            if (k == "id" or (isinstance(k, str) and k.endswith("_id"))) and v is not None and type(v) is not int:
                note("R8", f"{k}={v!r} is {type(v).__name__}, not int ({where})")
            if k in ("user_ids", "mentions", "member_user_ids") and isinstance(v, list) and any(type(x) is not int for x in v):
                note("R8", f"{k}={short(v)} has non-int items ({where})")
            walk(v, where, depth + 1)
    elif isinstance(o, list):
        for x in o:
            walk(x, where, depth + 1)


def api(method, path, body=None, tok=None, node=0, raw=None, headers=None, timeout=5):
    r = call(method, path, body, token=tok, node=node, timeout=timeout, raw_body=raw, headers=headers)
    if r.status >= 400 and not (isinstance(r.json, dict) and isinstance(r.json.get("error"), str)
                                and r.ctype.startswith("application/json")):
        note("R1", f"{r.status} not a JSON {{\"error\": ...}} body: {r.ctype or 'no content-type'} {r.text[:40]!r} ({r.where})")
    if isinstance(r.json, (dict, list)):
        walk(r.json, r.where)
    return r


def ex(rid, desc, r, status, keys=None):
    """Assert the status; keys = the exact top-level key set of the JSON body."""
    if r.status != status:
        got = r.text if r.status == 0 else f"{r.status} {r.text[:70]}"
        return ck(rid, desc, False, f"expected {status}, got {got} ({r.where})")
    if keys is not None:
        if not isinstance(r.json, dict):
            return ck(rid, desc, False, f"expected a JSON object, got {r.text[:60]!r} ({r.where})")
        if set(r.json) != set(keys):
            return ck(rid, desc, False, f"top-level keys {sorted(r.json)} != {sorted(keys)} ({r.where})")
    return ck(rid, desc, True)


def block(rids, fn):
    """Run fn if any of rids is selected; a setup failure (CheckError) or crash FAILs the first selected rule."""
    sel = [r for r in rids if rep.want(r)]
    if not sel:
        return
    try:
        fn()
    except CheckError as e:
        ck(sel[0], "setup", False, str(e))
    except Exception as e:  # noqa: BLE001
        ck(sel[0], "check crashed", False, f"{type(e).__name__}: {e}")


def want(rid):
    return rep.selected(rid)

# ---------------------------------------------------------------- setup helpers (raise CheckError)


def sfail(what, r, exp):
    return CheckError(f"setup: {what} expected {exp}, got {r.status} {r.text[:80]} ({r.where})")


def need(r, status, what, key=None):
    if r.status != status or (key is not None and not isinstance(r.get(key), (dict, list, int))):
        raise sfail(what, r, f"{status}" + (f" {{{key}}}" if key else ""))
    return r.get(key) if key else r.json


def reg(prefix):
    tok, user = register(prefix)
    return tok, user


def mk_ws(tok, prefix="ws"):
    ws, gen = create_workspace(tok, prefix)
    return ws, gen


def mk_ch(tok, slug, private=False):
    return create_channel(tok, slug, prefix="c", is_private=private)


def join(tok, cid, node=0):
    return need(api("POST", f"/api/channels/{cid}/join", tok=tok, node=node), 200, f"join channel {cid}", "channel")


def post(tok, cid, body="hello", node=0, **extra):
    b = {"body": body, **extra}
    return need(api("POST", f"/api/channels/{cid}/messages", b, tok=tok, node=node), 201, f"post {body[:20]!r}", "message")


def hist(tok, cid):
    return need(api("GET", f"/api/channels/{cid}/messages?limit=200", tok=tok), 200, "history", "messages")


def mentions_of(tok, cid, body, node=0):
    return post(tok, cid, body, node=node).get("mentions")


def set_role(tok, slug, uid, role):
    need(api("PATCH", f"/api/workspaces/{slug}/members/{uid}", {"role": role}, tok=tok), 200, f"set role {role}")


def rstate(tok, cid):
    return need(api("GET", f"/api/channels/{cid}/read", tok=tok), 200, "GET read", "read_state")


def multipart(parts):
    """parts: [(name, filename or None, content_type or None, bytes, extra_disposition)] -> (body, content-type)."""
    b = "chkbnd" + secrets.token_hex(8)
    out = []
    for name, fn, ct, data, extra in parts:
        disp = f'Content-Disposition: form-data; name="{name}"'
        if fn is not None:
            disp += f'; filename="{fn}"'
        disp += extra or ""
        head = f"--{b}\r\n{disp}\r\n" + (f"Content-Type: {ct}\r\n" if ct else "") + "\r\n"
        out.append(head.encode() + data + b"\r\n")
    return b"".join(out) + f"--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}"


def upload(tok, data, filename="f.bin", ctype="application/octet-stream", node=0, parts=None):
    body, ct = multipart(parts if parts is not None else [("file", filename, ctype, data, "")])
    return api("POST", "/api/files", raw=body, tok=tok, node=node, headers={"Content-Type": ct}, timeout=25)


def up(tok, data=b"data", filename="f.txt", ctype="text/plain"):
    return need(upload(tok, data, filename, ctype), 201, f"upload {filename}", "file")


def subscribe(tok, cid, node=0):
    ws = ws_connect(node, tok)
    if ws is None:
        raise CheckError(f"setup: WebSocket connect on node{node}: {ws_error()}")
    ws_send_json(ws, {"type": "subscribe", "channel_id": cid})
    f = ws_wait_for(ws, lambda f: f.get("type") == "subscribed" and f.get("channel_id") == cid, timeout=2)
    if f is None:
        ws_close(ws)
        raise CheckError(f"setup: no 'subscribed' for channel {cid} on node{node}: {ws_error()}")
    return ws, f.get("head_event_id")


def frames(ws, quiet=0.4, max_time=2.5, kinds=None):
    got = [f for f in ws_drain(ws, quiet=quiet, max_time=max_time) if isinstance(f, dict)]
    return [f for f in got if kinds is None or f.get("type") in kinds]


def until(fn, secs=1.5, step=0.1):
    end = time.monotonic() + secs
    while True:
        v = fn()
        if v or time.monotonic() > end:
            return v
        time.sleep(step)

# ---------------------------------------------------------------- base fixtures

ensure_cluster(rep)
O_t, O = reg("own")          # workspace owner
M_t, M = reg("mem")          # member, in channel C
X_t, X = reg("out")          # in no workspace
W, GEN = mk_ws(O_t, "feat")
SLUG, WID = W["slug"], W["id"]
join(M_t, GEN["id"])         # open workspace: M becomes a member
C = mk_ch(O_t, SLUG)["id"]
join(M_t, C)

# ---------------------------------------------------------------- R1/R2 on C routes


def t_R2():
    routes = [("C2", "POST", "/api/messages/1/reactions", {"emoji": "x"}), ("C3", "DELETE", "/api/messages/1/reactions/x", None),
              ("C5", "POST", "/api/dms", {"user_id": 1}), ("C8", "POST", "/api/files", None), ("C11", "GET", "/api/files/1", None),
              ("C12", "GET", "/api/files/1/download", None), ("C22", "GET", f"/api/workspaces/{SLUG}/groups", None),
              ("C23", "POST", f"/api/workspaces/{SLUG}/groups", {"handle": "zz"}),
              ("C24", "PATCH", f"/api/workspaces/{SLUG}/groups/zz", {"name": "z"}),
              ("C25", "DELETE", f"/api/workspaces/{SLUG}/groups/zz", None),
              ("C30", "GET", "/api/users/1", None), ("C31", "PATCH", "/api/users/me", {"status_text": "x"})]
    for owner, m, p, b in routes:
        if not avail(owner):
            continue
        for label, h in (("no Authorization", None), ("unknown token", {"Authorization": "Bearer nope-" + secrets.token_hex(8)})):
            r = api(m, p, b, headers=h)
            ex("R2", f"{label} on {m} {p} -> 401", r, 401)


block(["R2"], t_R2)

# ---------------------------------------------------------------- C.1 reactions


def t_reactions():
    mid = post(O_t, C, "react to me")["id"]
    ws, _ = subscribe(O_t, C, node=1)
    try:
        path = f"/api/messages/{mid}/reactions"
        r = api("POST", path, {"emoji": "👍"}, tok=O_t)
        if ex("C2", "first reaction -> 200 {reactions} (not 201)", r, 200, {"reactions"}):
            eqv("C1", "one reaction -> [{emoji, count 1, user_ids [O]}]", r.get("reactions"), [{"emoji": "👍", "count": 1, "user_ids": [O["id"]]}], r.where)
        r = api("POST", path, {"emoji": "👍"}, tok=M_t, node=2)
        ex("C2", "second user's reaction -> 200", r, 200, {"reactions"})
        eqv("C1", "user_ids in reaction order, count 2", r.get("reactions"), [{"emoji": "👍", "count": 2, "user_ids": [O["id"], M["id"]]}], r.where)
        r = api("POST", path, {"emoji": "🎉"}, tok=O_t)
        eqv("C1", "emojis in order of first use", r.get("reactions"),
            [{"emoji": "👍", "count": 2, "user_ids": [O["id"], M["id"]]}, {"emoji": "🎉", "count": 1, "user_ids": [O["id"]]}], r.where)
        r = api("POST", path, {"emoji": "👍"}, tok=O_t, node=1)
        if ex("C2", "repeat reaction -> 200", r, 200, {"reactions"}):
            eqv("C2", "repeat adds nothing", r.get("reactions"),
                [{"emoji": "👍", "count": 2, "user_ids": [O["id"], M["id"]]}, {"emoji": "🎉", "count": 1, "user_ids": [O["id"]]}], r.where)
        m = next((x for x in hist(M_t, C) if x.get("id") == mid), None)
        eqv("C1", "history MessageObj carries the same reactions", (m or {}).get("reactions"),
            [{"emoji": "👍", "count": 2, "user_ids": [O["id"], M["id"]]}, {"emoji": "🎉", "count": 1, "user_ids": [O["id"]]}], "GET history")
        for bad in ({"emoji": ""}, {}, {"emoji": 5}, {"emoji": None}):
            ex("C2", f"emoji {short(bad)} -> 400", api("POST", path, bad, tok=O_t), 400)
        ex("C2", "unknown message -> 404", api("POST", f"/api/messages/{BIG}/reactions", {"emoji": "x"}, tok=O_t), 404)
        priv = mk_ch(O_t, SLUG, private=True)["id"]
        pm = post(O_t, priv, "secret")["id"]
        ex("C2", "outsider on a private channel's message -> 403", api("POST", f"/api/messages/{pm}/reactions", {"emoji": "x"}, tok=X_t), 403)
        arch = mk_ch(O_t, SLUG)["id"]
        am = post(O_t, arch, "old")["id"]
        need(api("POST", f"/api/channels/{arch}/archive", tok=O_t), 200, "archive")
        ex("C2", "archived channel -> 423", api("POST", f"/api/messages/{am}/reactions", {"emoji": "x"}, tok=O_t), 423)
        ex("C3", "archived channel DELETE -> 423", api("DELETE", f"/api/messages/{am}/reactions/x", tok=O_t), 423)
        dm_ = post(O_t, C, "to delete")["id"]
        need(api("DELETE", f"/api/messages/{dm_}", tok=O_t), 200, "delete message")
        ex("C2", "deleted message -> 404", api("POST", f"/api/messages/{dm_}/reactions", {"emoji": "x"}, tok=O_t), 404)
        # C3
        r = api("DELETE", f"{path}/{quote('👍', safe='')}", tok=M_t, node=2)
        if ex("C3", "DELETE own reaction (URL-encoded emoji) -> 200 {reactions}", r, 200, {"reactions"}):
            eqv("C3", "only the caller's reaction is removed", r.get("reactions"),
                [{"emoji": "👍", "count": 1, "user_ids": [O["id"]]}, {"emoji": "🎉", "count": 1, "user_ids": [O["id"]]}], r.where)
        r = api("DELETE", f"{path}/{quote('🎉', safe='')}", tok=M_t)
        if ex("C3", "DELETE of a reaction the caller does not have -> 200", r, 200, {"reactions"}):
            eqv("C3", "other users' reactions stay", r.get("reactions"),
                [{"emoji": "👍", "count": 1, "user_ids": [O["id"]]}, {"emoji": "🎉", "count": 1, "user_ids": [O["id"]]}], r.where)
        r = api("DELETE", f"{path}/{quote('🎉', safe='')}", tok=O_t)
        eqv("C1", "emoji with no users left is dropped", r.get("reactions"), [{"emoji": "👍", "count": 1, "user_ids": [O["id"]]}], r.where)
        ex("C3", "unknown message -> 404", api("DELETE", f"/api/messages/{BIG}/reactions/x", tok=O_t), 404)
        # C4
        fr = frames(ws, kinds=("reaction.added", "reaction.removed"))
        got = [(f.get("type"), f.get("user_id"), f.get("emoji")) for f in fr]
        want_ = [("reaction.added", O["id"], "👍"), ("reaction.added", M["id"], "👍"), ("reaction.added", O["id"], "🎉"),
                 ("reaction.removed", M["id"], "👍"), ("reaction.removed", O["id"], "🎉")]
        who = {O["id"]: "O", M["id"]: "M"}
        brief = lambda l: " ".join(f"{t[9:]}:{who.get(u, u)}{e}" for t, u, e in l) or "NO frames"
        if ck("C4", "one event per change", got == want_, f"node1 subscriber got {brief(got)}; want {brief(want_)}"):
            keys = {"type", "event_id", "channel_id", "message_id", "emoji", "user_id", "reactions"}
            bad = [f for f in fr if set(f) != keys or f.get("message_id") != mid or f.get("channel_id") != C]
            ck("C4", "frame keys type,event_id,channel_id,message_id,emoji,user_id,reactions", not bad,
               f"got {short(bad[0], 120) if bad else ''}")
            eqv("C4", "reactions after the change in the last frame", fr[-1].get("reactions"),
                [{"emoji": "👍", "count": 1, "user_ids": [O["id"]]}], "reaction.removed frame")
    finally:
        ws_close(ws)


block(["C1", "C2", "C3", "C4"], t_reactions)

# ---------------------------------------------------------------- C.1 DMs


def t_dms():
    if not avail("C5"):
        return
    r = api("POST", "/api/dms", {"user_id": M["id"]}, tok=O_t)
    if not ex("C5", "POST /api/dms -> 200 {channel_id}", r, 200, {"channel_id"}):
        return
    dm = r.get("channel_id")
    ck("C5", "channel_id is an int", type(dm) is int, f"got {dm!r} ({r.where})")
    for bad in ({}, {"user_id": "abc"}, {"user_id": True}, {"user_id": None}, {"user_id": [M["id"]]}):
        ex("C5", f"body {short(bad)} -> 400", api("POST", "/api/dms", bad, tok=O_t), 400)
    ex("C5", "DM with yourself -> 400", api("POST", "/api/dms", {"user_id": O["id"]}, tok=O_t), 400)
    ex("C5", "unknown user -> 404", api("POST", "/api/dms", {"user_id": BIG}, tok=O_t), 404)
    if want("C6"):
        for label, tok, uid, node in (("repeat", O_t, M["id"], 1), ("other direction", M_t, O["id"], 2),
                                      ("numeric string id", M_t, str(O["id"]), 0)):
            r = api("POST", "/api/dms", {"user_id": uid}, tok=tok, node=node)
            if ex("C6", f"{label} -> 200", r, 200, {"channel_id"}):
                eqv("C6", f"{label} returns the same channel_id", r.get("channel_id"), dm, r.where)
    if want("C7"):
        ws, head = subscribe(M_t, dm, node=2)
        ws_close(ws)
        eqv("C7", "creating a DM emits nothing (head 0)", head, 0, "subscribe to the DM")
        r = api("POST", f"/api/channels/{dm}/join", tok=O_t)
        if ex("C7", "member joins own DM -> 200 {channel}", r, 200, {"channel"}):
            ch = r.get("channel") or {}
            lo, hi = sorted((O["id"], M["id"]))
            for k, v in (("is_dm", True), ("is_private", True), ("topic", ""), ("name", f"dm:{lo}:{hi}"), ("workspace_id", WID)):
                eqv("C7", f"DM ChannelObj {k} = {v!r} (shared workspace)", ch.get(k), v, r.where)
        r = api("GET", f"/api/channels/{dm}/members", tok=M_t)
        ids = sorted(u.get("id") for u in (r.get("members") or []) if isinstance(u, dict))
        eqv("C7", "DM members = the two users", ids, sorted((O["id"], M["id"])), r.where)
        post(O_t, dm, "hi M")
        post(M_t, dm, "hi O", node=1)
        bodies = [m.get("body") for m in hist(O_t, dm)]
        eqv("C7", "both users post and read", bodies, ["hi O", "hi M"], "GET DM history")
        ex("C7", "outsider reads DM history -> 403", api("GET", f"/api/channels/{dm}/messages", tok=X_t), 403)
        ex("C7", "outsider posts in DM -> 403", api("POST", f"/api/channels/{dm}/messages", {"body": "x"}, tok=X_t), 403)
        ex("C7", "outsider joins DM -> 403", api("POST", f"/api/channels/{dm}/join", tok=X_t), 403)
        Y_t, Y = reg("dmy")
        r = api("POST", "/api/dms", {"user_id": Y["id"]}, tok=X_t)
        if ex("C7", "DM between users with no shared workspace -> 200", r, 200, {"channel_id"}):
            r2 = api("POST", f"/api/channels/{r.get('channel_id')}/join", tok=Y_t)
            eqv("C7", "no shared workspace -> workspace_id 0", r2.get("channel", "workspace_id"), 0, r2.where)


block(["C5", "C6", "C7"], t_dms)

# ---------------------------------------------------------------- C.2 files


def t_files():
    if not avail("C8"):
        return
    data = b"hello world\n" * 3
    r = upload(O_t, data, "hello.txt", "text/plain")
    if not ex("C8", "upload -> 201 {file}", r, 201, {"file"}):
        return
    f = r.get("file") or {}
    if ck("C8", "FileObj has exactly id, uploader_id, filename, content_type, size, created_at", set(f) == FILE_KEYS,
          f"keys {sorted(f)} ({r.where})"):
        for k, v in (("uploader_id", O["id"]), ("filename", "hello.txt"), ("content_type", "text/plain"), ("size", len(data))):
            eqv("C8", f"FileObj {k}", f.get(k), v, r.where)
        ck("C8", "id int, created_at R7", type(f.get("id")) is int and isinstance(f.get("created_at"), str) and bool(TS_RE.match(f["created_at"])),
           f"id={f.get('id')!r} created_at={f.get('created_at')!r} ({r.where})")
    r = upload(M_t, b"\x00\x01\x02", "raw.bin", None, node=1)
    if ex("C8", "part without Content-Type -> 201", r, 201, {"file"}):
        eqv("C8", "no part Content-Type -> application/octet-stream", r.get("file", "content_type"), "application/octet-stream", r.where)
    r = upload(M_t, b"", "empty.txt", "text/plain")
    if ex("C9", "empty file -> 201", r, 201, {"file"}):
        eqv("C9", "empty file size 0", r.get("file", "size"), 0, r.where)
    if want("C9"):
        before = up(O_t, b"a")["id"]
        r = upload(O_t, b"x" * (10 * MIB + 1), "big.bin")
        if ex("C9", "10 MiB + 1 byte -> 413", r, 413):
            ck("C9", "413 body is {error}", isinstance(r.json, dict) and "error" in r.json, f"got {r.text[:60]!r}")
        after = up(O_t, b"b")["id"]
        eqv("C9", "nothing stored by the 413 (next upload id = previous + 1)", after, before + 1, "POST /api/files")
        two = bytes(range(256)) * (2 * MIB // 256)
        r = upload(O_t, two, "two.bin", "application/x-test", node=2)
        if ex("C9", "2 MiB upload -> 201", r, 201, {"file"}):
            eqv("C9", "2 MiB size", r.get("file", "size"), 2 * MIB, r.where)
            d = api("GET", f"/api/files/{r.get('file', 'id')}/download", tok=O_t, timeout=15)
            ck("C9", "2 MiB download returns the same bytes", d.status == 200 and d.raw == two, f"status {d.status}, {len(d.raw)} bytes ({d.where})")
        r = upload(O_t, b"y" * (10 * MIB), "exact.bin")
        if ex("C9", "exactly 10 MiB -> 201", r, 201, {"file"}):
            eqv("C9", "10 MiB size", r.get("file", "size"), 10 * MIB, r.where)
    if want("C10"):
        ex("C10", "JSON body -> 400", api("POST", "/api/files", {"file": "x"}, tok=O_t), 400)
        ex("C10", "multipart without a file part -> 400", upload(O_t, b"", parts=[("other", "a.txt", "text/plain", b"x", "")]), 400)
        ex("C10", "file part without a filename (plain field) -> 400", upload(O_t, b"", parts=[("file", None, None, b"just text", "")]), 400)
    if want("C11"):
        r = api("GET", f"/api/files/{f.get('id')}", tok=O_t, node=1)    # M4: read as the uploader (S1 decides who else may)
        if ex("C11", "GET file by its uploader on node1 -> 200 {file}", r, 200, {"file"}):
            eqv("C11", "same FileObj", r.get("file"), f, r.where)
        ex("C11", "unknown file -> 404", api("GET", f"/api/files/{BIG}", tok=O_t), 404)
        ex("C11", "non-numeric file id -> 404", api("GET", "/api/files/abc", tok=O_t), 404)
    if want("C12"):
        d = api("GET", f"/api/files/{f.get('id')}/download", tok=O_t, node=2)    # M4: read as the uploader (S1)
        ck("C12", "download -> 200 with the exact bytes", d.status == 200 and d.raw == data, f"status {d.status}, body {d.raw[:30]!r} ({d.where})")
        eqv("C12", "Content-Type = stored content_type", d.headers.get("content-type"), "text/plain", d.where)
        eqv("C12", "Content-Disposition attachment; filename=\"hello.txt\"", d.headers.get("content-disposition"), 'attachment; filename="hello.txt"', d.where)
        r = upload(O_t, b"cv", parts=[("file", None, "application/pdf", b"cv", "; filename*=UTF-8''r%C3%A9sum%C3%A9%201.pdf")])
        if ex("C12", "upload with a non-ASCII filename -> 201", r, 201, {"file"}):
            eqv("C8", "FileObj filename is the part's filename (filename* decoded)", r.get("file", "filename"), "r\u00e9sum\u00e9 1.pdf", r.where)
            d = api("GET", f"/api/files/{r.get('file', 'id')}/download", tok=O_t)
            eqv("C12", "non-ASCII chars -> _ in the Content-Disposition filename", d.headers.get("content-disposition"),
                'attachment; filename="r_sum_ 1.pdf"', d.where)
            eqv("C12", "Content-Type application/pdf", d.headers.get("content-type"), "application/pdf", d.where)
        r = api("GET", f"/api/files/{BIG}/download", tok=O_t)
        ex("C12", "unknown file download -> 404", r, 404)


block(["C8", "C9", "C10", "C11", "C12"], t_files)


def t_attach():
    if not avail("C13"):
        return
    f1, f2, f3, f4 = (up(O_t, f"file{i}".encode(), f"f{i}.txt") for i in range(4))
    mf = up(M_t, b"mine", "m.txt")
    ws, _ = subscribe(M_t, C, node=1)
    try:
        r = api("POST", f"/api/channels/{C}/messages", {"body": "with files", "file_ids": [f2["id"], f1["id"]]}, tok=O_t)
        if ex("C13", "post with file_ids -> 201", r, 201, {"message"}):
            eqv("C13", "files = FileObjs in file_ids order", r.get("message", "files"), [f2, f1], r.where)
            mid = r.get("message", "id")
            m = next((x for x in hist(M_t, C) if x.get("id") == mid), {})
            eqv("C13", "history shows the files", m.get("files"), [f2, f1], "GET history")
            fr = ws_wait_for(ws, lambda x: x.get("type") == "message.created" and x.get("message", {}).get("id") == mid, timeout=2)
            eqv("C13", "message.created frame carries the files" if fr else "no message.created frame reached node1 in 2 s", (fr or {}).get("message", {}).get("files"), [f2, f1], "subscriber on node1")
            rr = api("POST", f"/api/channels/{C}/messages", {"body": "reply file", "parent_id": mid, "file_ids": [str(f4["id"])]}, tok=O_t)
            if ex("C13", "reply with file_ids (numeric string id) -> 201", rr, 201, {"message"}):
                eqv("C13", "reply files", rr.get("message", "files"), [f4], rr.where)
        n0 = len(hist(O_t, C))
        for label, ids, tok in (("already attached file", [f1["id"]], O_t), ("another user's file", [mf["id"]], O_t),
                                ("same file twice", [f3["id"], f3["id"]], O_t), ("unknown file", [BIG], O_t),
                                ("non-id item", ["abc"], O_t), ("file_ids not a list", f3["id"], O_t)):
            ex("C13", f"{label} -> 400", api("POST", f"/api/channels/{C}/messages", {"body": "x", "file_ids": ids}, tok=tok), 400)
        eqv("C13", "nothing stored by the 400s", len(hist(O_t, C)), n0, "GET history")
        r = api("POST", f"/api/channels/{C}/messages", {"body": "f3 now", "file_ids": [f3["id"]]}, tok=O_t)
        if ex("C13", "a file rejected with a 400 is still attachable -> 201", r, 201, {"message"}):
            eqv("C13", "files [f3]", r.get("message", "files"), [f3], r.where)
        for v in (None, []):
            r = api("POST", f"/api/channels/{C}/messages", {"body": "nofiles", "file_ids": v}, tok=O_t)
            if ex("C13", f"file_ids {v!r} -> 201", r, 201, {"message"}):
                eqv("C13", f"file_ids {v!r} -> files []", r.get("message", "files"), [], r.where)
    finally:
        ws_close(ws)


block(["C13"], t_attach)

# ---------------------------------------------------------------- C.3 slash commands


def t_slash():
    if not avail("C14"):
        return
    ch = mk_ch(O_t, SLUG)["id"]
    join(M_t, ch)
    ws, h0 = subscribe(M_t, ch, node=2)
    try:
        if want("C14"):
            for b in ("/foo bar", "/", "/ me hi", "/ME hi", "/Shrug"):
                ex("C14", f"unknown command {b!r} -> 400", api("POST", f"/api/channels/{ch}/messages", {"body": b}, tok=O_t), 400)
            eqv("C14", "nothing stored by unknown commands", hist(O_t, ch), [], "GET history")
            ex("C14", "unknown command in a reply -> 400", api("POST", f"/api/channels/{C}/messages",
               {"body": "/nope", "parent_id": post(O_t, C, "parent")["id"]}, tok=O_t), 400)
            m = post(O_t, ch, "//literal")
            eqv("C14", "//literal stored unchanged", m.get("body"), "//literal", "POST //literal")
            p = post(O_t, ch, "thread parent")
            rr = api("POST", f"/api/channels/{ch}/messages", {"body": "/shrug", "parent_id": p["id"]}, tok=M_t)
            if ex("C14", "command in a reply -> 201", rr, 201, {"message"}):
                eqv("C14", "reply /shrug body", rr.get("message", "body"), SHRUG, rr.where)
        if want("C15"):
            m = post(O_t, ch, "/me waves")
            eqv("C15", "/me body kept literally", m.get("body"), "/me waves", "POST /me waves")
            for b in ("/me", "/me   "):
                ex("C15", f"{b!r} -> 400", api("POST", f"/api/channels/{ch}/messages", {"body": b}, tok=O_t), 400)
        if want("C16"):
            eqv("C16", "/shrug alone -> the emoticon", post(O_t, ch, "/shrug").get("body"), SHRUG, "POST /shrug")
            eqv("C16", "/shrug text -> text + space + emoticon", post(M_t, ch, "/shrug  ok then ", node=1).get("body"),
                "ok then " + SHRUG, "POST /shrug  ok then ")
        frames(ws, quiet=0.2, max_time=1)
        n0 = len(hist(O_t, ch))
        if want("C17") or want("C18"):
            r = api("POST", f"/api/channels/{ch}/messages", {"body": "/topic  Sprint 42 "}, tok=M_t)
            if ex("C17", "/topic -> 201 {message, channel}", r, 201, {"message", "channel"}):
                ck("C17", "message is null", r.json.get("message", 1) is None, f"got {short(r.json.get('message'))}")
                eqv("C18", "/topic sets the trimmed topic", r.get("channel", "topic"), "Sprint 42", r.where)
                eqv("C17", "channel is the updated ChannelObj", r.get("channel", "id"), ch, r.where)
            if want("C18"):
                fr = ws_wait_for(ws, "channel.updated", timeout=2)
                eqv("C18", "channel.updated frame with the new topic", (fr or {}).get("channel", {}).get("topic"), "Sprint 42", "subscriber on node2")
                r = api("POST", f"/api/channels/{ch}/messages", {"body": "/topic"}, tok=O_t)
                eqv("C18", "/topic with no text clears the topic", r.get("channel", "topic"), "", r.where)
                ex("C18", "/topic of 251 chars -> 400", api("POST", f"/api/channels/{ch}/messages", {"body": "/topic " + "t" * 251}, tok=O_t), 400)
                r = api("POST", f"/api/channels/{ch}/messages", {"body": "/topic " + "t" * 250}, tok=O_t)
                ex("C18", "/topic of 250 chars -> 201", r, 201, {"message", "channel"})
                N_t, N = reg("nch")
                join(N_t, GEN["id"])
                ex("C18", "workspace member who is not in the channel: /topic -> 403",
                   api("POST", f"/api/channels/{ch}/messages", {"body": "/topic hacked"}, tok=N_t), 403)
                ws_wait_for(ws, "channel.updated", timeout=1)
                ws_wait_for(ws, "channel.updated", timeout=1)
        if want("C17") or want("C19"):
            priv = mk_ch(O_t, SLUG, private=True)["id"]
            P_t, P = reg("inv")
            join(P_t, GEN["id"])
            wsp, _ = subscribe(O_t, priv, node=1)
            try:
                ex("C19", "before /invite the user cannot read the private channel", api("GET", f"/api/channels/{priv}/messages", tok=P_t), 403)
                r = api("POST", f"/api/channels/{priv}/messages", {"body": f"/invite @{P['username']}"}, tok=O_t)
                if ex("C17", "/invite -> 201 {message, channel, invited_user}", r, 201, {"message", "channel", "invited_user"}):
                    ck("C17", "/invite message is null", r.json.get("message", 1) is None, f"got {short(r.json.get('message'))}")
                    eqv("C19", "invited_user is the user", r.get("invited_user", "id"), P["id"], r.where)
                    eqv("C19", "channel is the private channel", r.get("channel", "id"), priv, r.where)
                fr = ws_wait_for(wsp, "member.joined", timeout=2)
                eqv("C19", "member.joined for the invited user", (fr or {}).get("user_id"), P["id"], "subscriber on node1")
                ex("C19", "invited user reads the channel -> 200", api("GET", f"/api/channels/{priv}/messages", tok=P_t), 200)
                post(P_t, priv, "thanks")
                r = api("POST", f"/api/channels/{priv}/messages", {"body": f"/invite @{P['username']}"}, tok=O_t)
                ex("C19", "repeat /invite -> 201", r, 201, {"message", "channel", "invited_user"})
                extra = frames(wsp, quiet=0.3, max_time=1, kinds=("member.joined",))
                ck("C19", "repeat /invite emits no member.joined", not extra, f"got {short(extra)}")
                for b in ("/invite @nobody_" + secrets.token_hex(4), f"/invite @{X['username']}", f"/invite {P['username']}",
                          f"/invite @{P['username']} @{M['username']}", "/invite"):
                    ex("C19", f"{b[:40]!r} -> 400", api("POST", f"/api/channels/{priv}/messages", {"body": b}, tok=O_t), 400)
            finally:
                ws_close(wsp)
        if want("C17"):
            eqv("C17", "side-effect commands store no message", len(hist(O_t, ch)), n0, "GET history")
            fr = frames(ws, quiet=0.3, max_time=1, kinds=("message.created",))
            ck("C17", "side-effect commands emit no message.created", not fr, f"got {short(fr)}")
        if want("C20"):
            ex("C20", "member /archive -> 403", api("POST", f"/api/channels/{ch}/messages", {"body": "/archive"}, tok=M_t), 403)
            r = api("POST", f"/api/channels/{ch}/messages", {"body": "/archive now"}, tok=O_t)
            if ex("C20", "owner /archive -> 201 {message, channel}", r, 201, {"message", "channel"}):
                eqv("C20", "/archive -> is_archived true", r.get("channel", "is_archived"), True, r.where)
            fr = ws_wait_for(ws, "channel.archived", timeout=2)
            ck("C20", "channel.archived frame", fr is not None, f"{ws_error()} (subscriber on node2)")
            ex("C20", "normal post in the archived channel -> 423", api("POST", f"/api/channels/{ch}/messages", {"body": "hi"}, tok=O_t), 423)
            ex("C20", "/topic in the archived channel -> 423", api("POST", f"/api/channels/{ch}/messages", {"body": "/topic x"}, tok=O_t), 423)
            ex("C20", "/archive in the archived channel -> 423", api("POST", f"/api/channels/{ch}/messages", {"body": "/archive"}, tok=O_t), 423)
            ex("C20", "member /unarchive -> 403", api("POST", f"/api/channels/{ch}/messages", {"body": "/unarchive"}, tok=M_t), 403)
            r = api("POST", f"/api/channels/{ch}/messages", {"body": "/unarchive"}, tok=O_t, node=1)
            if ex("C20", "owner /unarchive in the archived channel -> 201", r, 201, {"message", "channel"}):
                eqv("C20", "/unarchive -> is_archived false", r.get("channel", "is_archived"), False, r.where)
            fr = ws_wait_for(ws, "channel.unarchived", timeout=2)
            ck("C20", "channel.unarchived frame", fr is not None, f"{ws_error()} (subscriber on node2)")
            r = api("POST", f"/api/channels/{ch}/messages", {"body": "/unarchive"}, tok=O_t)
            ex("C20", "repeat /unarchive -> 201", r, 201, {"message", "channel"})
            extra = frames(ws, quiet=0.3, max_time=1, kinds=("channel.unarchived", "channel.archived"))
            ck("C20", "repeat /unarchive emits nothing", not extra, f"got {short(extra)}")
            post(O_t, ch, "writable again")
    finally:
        ws_close(ws)


block(["C14", "C15", "C16", "C17", "C18", "C19", "C20"], t_slash)

# ---------------------------------------------------------------- C.4 groups


def gpath(slug, h=None):
    return f"/api/workspaces/{slug}/groups" + (f"/{h}" if h else "")


def t_groups():
    if not avail("C21"):
        return
    ws2, _ = mk_ws(O_t, "grp")
    s2 = ws2["slug"]
    A_t, A = reg("adm")
    G_t, G = reg("gst")
    for t in (A_t, G_t, M_t):
        need(api("POST", f"/api/channels/{_['id']}/join", tok=t), 200, "join general")
    set_role(O_t, s2, A["id"], "admin")
    set_role(O_t, s2, G["id"], "guest")
    r = api("GET", gpath(s2), tok=M_t)
    if ex("C22", "GET groups -> 200 {groups}", r, 200, {"groups"}):
        eqv("C22", "no groups -> []", r.get("groups"), [], r.where)
    h1 = "eng-" + secrets.token_hex(3)
    r = api("POST", gpath(s2), {"handle": h1, "name": "Engineering", "user_ids": [M["id"], O["id"], M["id"]]}, tok=M_t)
    if not ex("C23", "member creates a group (user_ids repeats one id) -> 201 {group}", r, 201, {"group"}):
        return
    g1 = r.get("group") or {}
    if ck("C21", "GroupObj has exactly id, handle, name, member_user_ids", set(g1) == GROUP_KEYS, f"keys {sorted(g1)} ({r.where})"):
        eqv("C21", "member_user_ids in user_ids order, deduped", g1.get("member_user_ids"), [M["id"], O["id"]], r.where)
        eqv("C21", "handle and name", (g1.get("handle"), g1.get("name")), (h1, "Engineering"), r.where)
    h2 = "ops_" + secrets.token_hex(3)
    r = api("POST", gpath(s2), {"handle": h2, "user_ids": [str(A["id"])]}, tok=G_t, node=1)
    if ex("C23", "guest creates a group -> 201", r, 201, {"group"}):
        eqv("C23", "name absent -> the handle", r.get("group", "name"), h2, r.where)
        eqv("C23", "numeric-string user id accepted", r.get("group", "member_user_ids"), [A["id"]], r.where)
    r = api("POST", gpath(s2), {"handle": "e" + secrets.token_hex(3)}, tok=O_t)
    if ex("C23", "no user_ids -> 201", r, 201, {"group"}):
        eqv("C23", "user_ids absent -> []", r.get("group", "member_user_ids"), [], r.where)
    h3 = r.get("group", "handle")
    ex("C23", "outsider -> 403", api("POST", gpath(s2), {"handle": "zz" + secrets.token_hex(3)}, tok=X_t), 403)
    ex("C23", "unknown slug -> 404", api("POST", gpath("no-such-" + secrets.token_hex(3)), {"handle": "zz"}, tok=O_t), 404)
    for bad in ({"handle": "Eng"}, {"handle": "-x"}, {"handle": "a b"}, {"handle": ""}, {"handle": "a" * 33}, {"handle": 5},
                {}, {"handle": "channel"}, {"handle": "here"}, {"handle": "okh", "name": ""}, {"handle": "okh", "name": "   "},
                {"handle": "okh", "name": "n" * 81}, {"handle": "okh", "name": 5}, {"handle": "okh", "user_ids": "x"},
                {"handle": "okh", "user_ids": [X["id"]]}, {"handle": "okh", "user_ids": ["abc"]}, {"handle": "okh", "user_ids": [BIG]}):
        ex("C23", f"body {short(bad, 50)} -> 400", api("POST", gpath(s2), bad, tok=O_t), 400)
    ex("C23", "duplicate handle -> 409", api("POST", gpath(s2), {"handle": h1}, tok=O_t, node=2), 409)
    r = api("GET", gpath(s2), tok=G_t, node=2)
    if ex("C22", "guest lists groups -> 200", r, 200, {"groups"}):
        eqv("C22", "groups in id order", [g.get("handle") for g in r.get("groups") or []], [h1, h2, h3], r.where)
        eqv("C22", "listed GroupObj equals the created one", (r.get("groups") or [{}])[0], g1, r.where)
    ex("C22", "outsider -> 403", api("GET", gpath(s2), tok=X_t), 403)
    ex("C22", "unknown slug -> 404", api("GET", gpath("no-such-" + secrets.token_hex(3)), tok=O_t), 404)
    # C24
    if want("C24"):
        r = api("PATCH", gpath(s2, h1), {"name": "Eng Team"}, tok=M_t)
        if ex("C24", "creator PATCH name -> 200 {group}", r, 200, {"group"}):
            eqv("C24", "name changed, members kept", (r.get("group", "name"), r.get("group", "member_user_ids")), ("Eng Team", [M["id"], O["id"]]), r.where)
        r = api("PATCH", gpath(s2, h1), {"user_ids": [A["id"], M["id"]], "handle": "renamed"}, tok=O_t, node=1)
        if ex("C24", "workspace owner PATCH user_ids -> 200", r, 200, {"group"}):
            eqv("C24", "user_ids replaces the members; handle key ignored", (r.get("group", "member_user_ids"), r.get("group", "handle"), r.get("group", "name")),
                ([A["id"], M["id"]], h1, "Eng Team"), r.where)
        ex("C24", "admin (not creator) -> 403", api("PATCH", gpath(s2, h1), {"name": "x"}, tok=A_t), 403)
        ex("C24", "other member -> 403", api("PATCH", gpath(s2, h2), {"name": "x"}, tok=M_t), 403)
        ex("C24", "outsider -> 403", api("PATCH", gpath(s2, h1), {"name": "x"}, tok=X_t), 403)
        ex("C24", "unknown handle -> 404", api("PATCH", gpath(s2, "nope-" + secrets.token_hex(3)), {"name": "x"}, tok=O_t), 404)
        for bad in ({"name": ""}, {"name": 5}, {"user_ids": [X["id"]]}, {"user_ids": "x"}):
            ex("C24", f"PATCH {short(bad)} -> 400", api("PATCH", gpath(s2, h1), bad, tok=O_t), 400)
        r = api("GET", gpath(s2), tok=M_t)
        eqv("C24", "a 403/400 PATCH changes nothing", (r.get("groups") or [{}])[0].get("member_user_ids"), [A["id"], M["id"]], r.where)
    # C25
    if want("C25"):
        ex("C25", "other member DELETE -> 403", api("DELETE", gpath(s2, h2), tok=M_t), 403)
        r = api("DELETE", gpath(s2, h2), tok=G_t)
        if ex("C25", "creator DELETE -> 200", r, 200, {"deleted"}):
            ck("C25", "body exactly {\"deleted\": true}", r.json.get("deleted") is True, f"got {r.text[:60]}")
        r = api("DELETE", gpath(s2, h2), tok=G_t, node=1)
        if ex("C25", "repeat DELETE -> 200", r, 200, {"deleted"}):
            ck("C25", "repeat body {\"deleted\": true}", r.json.get("deleted") is True, f"got {r.text[:60]}")
        ex("C25", "unknown handle DELETE -> 200", api("DELETE", gpath(s2, "never-" + secrets.token_hex(3)), tok=M_t), 200, {"deleted"})
        ex("C25", "owner deletes another's group -> 200", api("DELETE", gpath(s2, h3), tok=O_t), 200, {"deleted"})
        r = api("GET", gpath(s2), tok=M_t)
        eqv("C25", "deleted groups are gone", [g.get("handle") for g in r.get("groups") or []], [h1], r.where)
        ex("C25", "handle reusable after delete -> 201", api("POST", gpath(s2), {"handle": h2}, tok=M_t), 201, {"group"})
        ex("C25", "unknown slug -> 404", api("DELETE", gpath("no-such-" + secrets.token_hex(3), "x"), tok=O_t), 404)


block(["C21", "C22", "C23", "C24", "C25"], t_groups)

# ---------------------------------------------------------------- C.4 mentions


def t_mentions():
    if not avail("C26"):
        return
    ws3, gen3 = mk_ws(O_t, "men")
    s3 = ws3["slug"]
    B_t, B = reg("bee")
    K_t, K = reg("kay")
    D_t, D = reg("dee")
    for t in (B_t, K_t, D_t):
        join(t, gen3["id"])
    ch = mk_ch(O_t, s3)["id"]
    join(B_t, ch)
    join(K_t, ch)
    gh = "team-" + secrets.token_hex(3)
    need(api("POST", gpath(s3), {"handle": gh, "user_ids": [D["id"], K["id"], B["id"]]}, tok=O_t), 201, "create group")
    gh2 = "me" + secrets.token_hex(3)
    need(api("POST", gpath(s3), {"handle": gh2, "user_ids": [O["id"], B["id"]]}, tok=O_t), 201, "create group 2")
    bu, ku = B["username"], K["username"]
    socks = []
    try:
        if want("C26"):
            eqv("C26", f"@group lists user {D['id']}, who is not in this channel: not mentioned", mentions_of(O_t, ch, f"hi @{gh}, all"), [K["id"], B["id"]], "POST @group")
            eqv("C26", "@channel -> channel members except the author", mentions_of(O_t, ch, "@channel ping"), [B["id"], K["id"]], "POST @channel")
            eqv("C26", "@user-x mentions user", mentions_of(O_t, ch, f"@{bu}-x look"), [B["id"]], "POST @user-x")
            eqv("C26", "@channel-x is @channel", mentions_of(O_t, ch, "@channel-x"), [B["id"], K["id"]], "POST @channel-x")
            eqv("C26", "foo@user and @user@x.com mention nobody", mentions_of(O_t, ch, f"foo@{bu} @{bu}@x.com"), [], "POST in-word")
            eqv("C26", "unknown group-like token mentions nobody", mentions_of(O_t, ch, f"@{gh}zz @nobody-{secrets.token_hex(2)}"), [], "POST unknown")
            eqv("C26", "@username of a workspace member outside the channel", mentions_of(O_t, ch, f"@{D['username']}"), [D["id"]], "POST @D")
            other_ws, other_gen = mk_ws(O_t, "oth")
            join(K_t, other_gen["id"])
            hx = "zq" + secrets.token_hex(3)
            need(api("POST", gpath(other_ws["slug"]), {"handle": hx, "user_ids": [K["id"]]}, tok=O_t), 201, "group elsewhere")
            eqv("C26", "a group of another workspace is not expanded", mentions_of(O_t, ch, f"@{hx}"), [], "POST @other-group")
        if want("C27"):
            eqv("C27", "@here with no member online -> []", mentions_of(O_t, ch, "@here now"), [], "POST @here")
            wk = ws_connect(2, K_t)
            wo = ws_connect(0, O_t)
            socks += [wk, wo]
            if ck("C27", "WebSocket connect", wk is not None and wo is not None, ws_error()):
                eqv("C27", "@here -> the member with an open socket (node2, not subscribed); author excluded",
                    mentions_of(O_t, ch, "@here!", node=1), [K["id"]], "POST @here")
                wb = ws_connect(1, B_t)
                socks.append(wb)
                eqv("C27", "@here -> both online members, channel order", mentions_of(O_t, ch, "@here"), [B["id"], K["id"]], "POST @here")
                ws_close(wk)
                got = until(lambda: (lambda m: m if m == [B["id"]] else None)(mentions_of(O_t, ch, "@here")), secs=2, step=0.2)
                eqv("C27", "closed socket leaves @here (within 2 s)", got, [B["id"]], "POST @here after close")
                wd = ws_connect(0, D_t)
                socks.append(wd)
                eqv("C27", "online workspace member outside the channel is not @here", mentions_of(O_t, ch, "@here"), [B["id"]], "POST @here")
        if want("C28"):
            eqv("C28", f"merged, deduped; no author {O['id']}; no {D['id']} (in @group, not in channel)",
                mentions_of(O_t, ch, f"@{ku} @{gh} @{bu} @channel @{O['username']} @{gh2}"), [K["id"], B["id"]], "POST mixed")
            m = post(B_t, ch, f"@{gh} and @channel")
            eqv("C28", "author excluded from their own group/@channel", m.get("mentions"), [K["id"], O["id"]], "POST by B")
            r = api("PATCH", f"/api/messages/{m['id']}", {"body": f"now @{O['username']}"}, tok=B_t)
            eqv("C28", "edit recomputes mentions", r.get("message", "mentions"), [O["id"]], r.where)
        if want("C29"):
            b0, o0 = rstate(B_t, ch)["mention_count"], rstate(O_t, ch)["mention_count"]
            mentions_of(K_t, ch, f"@{bu} @{gh} @channel @here")
            eqv("C29", "one message mentioning B 4 ways -> mention_count +1", rstate(B_t, ch)["mention_count"], b0 + 1, "GET read (B)")
            mentions_of(O_t, ch, f"@{O['username']} @channel @{gh2} @here")
            o1 = rstate(O_t, ch)["mention_count"]
            # K's message above mentioned O via @channel: +1; O's own message must add nothing
            eqv("C29", "own message never raises own mention_count", o1, o0 + 1, "GET read (O)")
    finally:
        for s in socks:
            ws_close(s)


block(["C26", "C27", "C28", "C29"], t_mentions)

# ---------------------------------------------------------------- C.5 profiles


def t_profiles():
    if not avail("C30"):
        return
    r = api("GET", f"/api/users/{M['id']}", tok=X_t, node=1)
    if ex("C30", "GET /api/users/{id} -> 200 {user}", r, 200, {"user"}):
        u = r.get("user") or {}
        ck("C30", "UserObj keys (R10)", USER_KEYS <= set(u) and u.get("id") == M["id"] and u.get("username") == M["username"], f"got {short(u, 120)}")
    ex("C30", "unknown user -> 404", api("GET", f"/api/users/{BIG}", tok=O_t), 404)
    ex("C30", "non-numeric id -> 404", api("GET", "/api/users/abc", tok=O_t), 404)
    if not avail("C31"):
        return
    P_t, P = reg("prf")
    pid = P["id"]
    join(P_t, GEN["id"])
    msg = post(P_t, GEN["id"], "my message")
    if want("C31"):
        r = api("PATCH", "/api/users/me", {"status_text": "busy", "status_emoji": ":x:"}, tok=P_t)
        if ex("C31", "PATCH status_text + status_emoji -> 200 {user}", r, 200, {"user"}):
            u = r.get("user") or {}
            eqv("C31", "sent keys changed, others kept", {k: u.get(k) for k in ("status_text", "status_emoji", "display_name", "timezone", "username")},
                {"status_text": "busy", "status_emoji": ":x:", "display_name": P["display_name"], "timezone": "UTC", "username": P["username"]}, r.where)
        r = api("PATCH", "/api/users/me", {"display_name": "New Name", "timezone": "America/New_York", "avatar_url": "http://x/a.png",
                                           "username": "hacker_" + secrets.token_hex(3), "bogus": 1}, tok=P_t, node=1)
        if ex("C31", "PATCH display_name, timezone, avatar_url -> 200", r, 200, {"user"}):
            eqv("C31", "username and unknown keys ignored", r.get("user", "username"), P["username"], r.where)
        want_u = {"id": pid, "username": P["username"], "display_name": "New Name", "timezone": "America/New_York",
                  "avatar_url": "http://x/a.png", "status_text": "busy", "status_emoji": ":x:"}
        for node in (0, 2):
            r = api("GET", f"/api/users/{pid}", tok=O_t, node=node)
            u = r.get("user") or {}
            eqv("C31", f"persisted (GET /api/users/{{id}} node{node})", {k: u.get(k) for k in want_u}, want_u, r.where)
        r = api("GET", "/api/auth/me", tok=P_t, node=2)
        eqv("C31", "persisted (GET /api/auth/me)", (r.get("user") or {}).get("display_name"), "New Name", r.where)
        m = next((x for x in hist(O_t, GEN["id"]) if x.get("id") == msg["id"]), {})
        eqv("C31", "message author shows the new profile", (m.get("author") or {}).get("display_name"), "New Name", "GET history")
        r = api("PATCH", "/api/users/me", {}, tok=P_t)
        if ex("C31", "PATCH {} -> 200", r, 200, {"user"}):
            eqv("C31", "PATCH {} changes nothing", {k: (r.get("user") or {}).get(k) for k in want_u}, want_u, r.where)
        for k, v in (("display_name", "d" * 80), ("status_text", "s" * 100), ("status_emoji", "e" * 64), ("avatar_url", "a" * 500),
                     ("status_text", ""), ("timezone", "Asia/Tokyo"), ("timezone", "UTC")):
            ex("C31", f"{k} of {len(v)} chars ({v[:12]!r}) -> 200", api("PATCH", "/api/users/me", {k: v}, tok=P_t), 200, {"user"})
    if want("C32"):
        base = (api("GET", f"/api/users/{pid}", tok=P_t).get("user")) or {}
        for bad in ({"display_name": ""}, {"display_name": "   "}, {"display_name": "d" * 81}, {"display_name": None}, {"display_name": 5},
                    {"status_text": "s" * 101}, {"status_emoji": "e" * 65}, {"avatar_url": "a" * 501}, {"status_text": None},
                    {"timezone": "Mars/Olympus"}, {"timezone": ""}, {"timezone": "+05:00"}, {"timezone": 5}, {"timezone": None},
                    {"status_text": "changed?", "timezone": "Nope/Nope"}):
            ex("C32", f"PATCH {short(bad, 50)} -> 400", api("PATCH", "/api/users/me", bad, tok=P_t), 400)
        r = api("GET", f"/api/users/{pid}", tok=P_t, node=1)
        eqv("C32", "a 400 PATCH changes nothing", r.get("user"), base, r.where)
    if want("C33"):
        Q_t, Q = reg("qq")
        s0 = ws_connect(0, X_t)
        s1, h1 = subscribe(M_t, C, node=1)
        s2 = ws_connect(2, O_t)
        try:
            if not ck("C33", "WebSocket connects", s0 is not None and s2 is not None, ws_error()):
                return
            for s in (s0, s1, s2):      # frames of PATCHes committed just before the connect (tailer poll window)
                frames(s, quiet=0.3, max_time=1)
            r = api("PATCH", "/api/users/me", {"status_text": "on air"}, tok=Q_t, node=1)
            u = r.get("user")
            for label, s in (("node0 unsubscribed socket", s0), ("node1 subscribed socket", s1), ("node2 socket", s2)):
                got = [f for f in frames(s, quiet=0.4, max_time=2) if f.get("type") == "user.updated"]
                if ck("C33", f"exactly one user.updated on the {label}", len(got) == 1, f"got {len(got)} user.updated frames: {short([g.get('user', {}).get('id') for g in got])} (Q={Q['id']})"):
                    eqv("C33", f"frame is exactly {{type, user}} with the new UserObj ({label})", got[0], {"type": "user.updated", "user": u}, label)
            ex("C33", "400 PATCH", api("PATCH", "/api/users/me", {"timezone": "Bad/Zone"}, tok=Q_t), 400)
            got = [f for f in frames(s0, quiet=0.4, max_time=1.2) if f.get("type") == "user.updated"]
            ck("C33", "a 400 PATCH sends no user.updated", not got, f"got {short(got)}")
            s3, h3 = subscribe(M_t, C, node=2)
            ws_close(s3)
            eqv("C33", "head_event_id of a channel unchanged by profile updates", h3, h1, "subscribe again")
            s4 = ws_connect(0, M_t)
            ws_send_json(s4, {"type": "resume", "channel_id": C, "since_event_id": max(0, h1 - 3)})
            seen = []
            f = ws_wait_for(s4, "resumed", timeout=2, seen=seen)
            ws_close(s4)
            ck("C33", "resume replays no user.updated", f is not None and not [x for x in seen if x.get("type") == "user.updated"],
               f"resumed={f is not None}, replay types {[x.get('type') for x in seen][:8]}")
        finally:
            for s in (s0, s1, s2):
                ws_close(s)


block(["C30", "C31", "C32", "C33"], t_profiles)

# ---------------------------------------------------------------- cross-cutting results

for rid in ("R1", "R8"):
    if want(rid):
        msgs = GLOB[rid]
        ck(rid, {"R1": "every error on C routes is a JSON {error} object", "R8": "every id in C responses is an int"}[rid],
           not msgs, f"{GCOUNT[rid]} violation(s), e.g. {msgs[0] if msgs else ''}")
rep.finish()

#!/usr/bin/env python3
"""Access-rule checks (M4): S1 files, S2 leave, S3 deleted text in the event log, S4 WebSocket subscribe / resume.

usage: bash check_security_1.sh
Each rule plants data as its legitimate users (an owner O and a member M), then tries to read it as users who must
not see it (X in no workspace, a guest G, a member outside the channel) and expects 403, 404, an error frame or
no trace of the planted text. Every rule also keeps the allowed reads working (uploader, channel members).
Default output: the first FAIL line of each failing rule + SKIP lines + RESULT.
"""
import os, sys
_D = os.path.dirname(os.path.abspath(__file__))  # common/ is ../common, or ../../common when packaged as /spec/<c>/checks
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
from lib import *  # noqa: F401,F403
import json
import secrets

RULES = [
    ("S1", "files: only the uploader and readers of the message's channel"),
    ("S2", "leave hides a channel the caller cannot reach"),
    ("S3", "deleted text is gone from the replayed event log"),
    ("S4", "subscribe / resume need access to the channel"),
]
rep = Reporter("security", rules=RULES)
BIG = 999999999
FAILN = {}

# ---------------------------------------------------------------- reporting helpers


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


def ex(rid, desc, r, status, keys=None):
    """Assert the status; keys = the exact top-level key set of the JSON body. A 4xx must be a JSON {error}."""
    if r.status != status:
        got = r.text if r.status == 0 else f"{r.status} {r.text[:70]}"
        return ck(rid, desc, False, f"expected {status}, got {got} ({r.where})")
    if status >= 400 and not (isinstance(r.json, dict) and isinstance(r.json.get("error"), str)
                              and r.ctype.startswith("application/json")):
        return ck(rid, desc, False, f"{status} must be a JSON {{\"error\": ...}} body, got {r.ctype or 'no content-type'} {r.text[:40]!r} ({r.where})")
    if keys is not None and (not isinstance(r.json, dict) or set(r.json) != set(keys)):
        return ck(rid, desc, False, f"top-level keys {sorted(r.json) if isinstance(r.json, dict) else r.text[:40]!r} != {sorted(keys)} ({r.where})")
    return ck(rid, desc, True)


def block(rid, fn):
    """Run fn if rid is selected; a setup failure (CheckError) or crash FAILs the rule."""
    if not rep.want(rid):
        return
    try:
        fn()
    except CheckError as e:
        ck(rid, "setup", False, str(e))
    except Exception as e:  # noqa: BLE001
        ck(rid, "check crashed", False, f"{type(e).__name__}: {e}")

# ---------------------------------------------------------------- setup helpers (raise CheckError)


def api(method, path, body=None, tok=None, node=0, raw=None, headers=None, timeout=5):
    return call(method, path, body, token=tok, node=node, timeout=timeout, raw_body=raw, headers=headers)


def need(r, status, what, key=None):
    if r.status != status or (key is not None and not isinstance(r.get(key), (dict, list, int))):
        raise CheckError(f"setup: {what} expected {status}" + (f" {{{key}}}" if key else "") + f", got {r.status} {r.text[:80]} ({r.where})")
    return r.get(key) if key else r.json


def join(tok, cid):
    return need(api("POST", f"/api/channels/{cid}/join", tok=tok), 200, f"join channel {cid}", "channel")


def post(tok, cid, body, node=0, **extra):
    return need(api("POST", f"/api/channels/{cid}/messages", {"body": body, **extra}, tok=tok, node=node), 201, f"post {body[:20]!r}", "message")


def up(tok, data, filename):
    b = "chkbnd" + secrets.token_hex(8)
    raw = (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
           f"Content-Type: text/plain\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
    r = api("POST", "/api/files", raw=raw, tok=tok, headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    return need(r, 201, f"upload {filename}", "file")


def word(tag):
    """A fresh text that appears nowhere else: finding it in an answer proves a leak."""
    return f"{tag}-{secrets.token_hex(6)}"


def sock(tok, node, who):
    ws = ws_connect(node, tok)
    if ws is None:
        raise CheckError(f"setup: WebSocket connect as {who} on node{node}: {ws_error()}")
    return ws


def ask(ws, frame, cid):
    """Send subscribe/resume; -> (durable frames of cid that came first, the subscribed/resumed/error frame or None)."""
    ws_send_json(ws, frame)
    seen = []
    f = ws_wait_for(ws, lambda g: g.get("type") in ("subscribed", "resumed", "error") and g.get("channel_id", cid) == cid,
                    timeout=2.5, seen=seen)
    return [g for g in seen if isinstance(g, dict) and g.get("channel_id") == cid and "event_id" in g], f


def refused(rid, desc, ws, frame, cid, who):
    """The answer to frame must be the B38 error frame with channel_id, with no event of cid before it."""
    got, f = ask(ws, frame, cid)
    ok = isinstance(f, dict) and f.get("type") == "error" and isinstance(f.get("error"), str) and f.get("channel_id") == cid and not got
    return ck(rid, desc, ok, f"expected {{type:error, error, channel_id:{cid}}} and no events, got "
              f"{len(got)} event frame(s) then {json.dumps(f)[:70] if f else ws_error()} ({who}: {frame['type']} channel {cid})")

# ---------------------------------------------------------------- base fixtures

ensure_cluster(rep)
O_t, O = register("own")          # owner of W (open) and W2 (invite_only)
M_t, M = register("mem")          # member of W, in #general and C
G_t, G = register("gst")          # guest of W, only in #general
X_t, X = register("out")          # in no workspace
W, GEN = create_workspace(O_t, "sec")
SLUG = W["slug"]
join(M_t, GEN["id"])              # open workspace: M and G become members
join(G_t, GEN["id"])
need(api("PATCH", f"/api/workspaces/{SLUG}/members/{G['id']}", {"role": "guest"}, tok=O_t), 200, "make G a guest")
C = create_channel(O_t, SLUG, "pub")["id"]                                   # public, O and M
join(M_t, C)
TOPIC = word("topic")
P = create_channel(O_t, SLUG, "priv", is_private=True, topic=TOPIC)["id"]    # private, O only
DM = need(api("POST", "/api/dms", {"user_id": M["id"]}, tok=O_t), 200, "open a DM O-M", "channel_id")
W2, _ = create_workspace(O_t, "lock")
need(api("PATCH", f"/api/workspaces/{W2['slug']}", {"join_mode": "invite_only"}, tok=O_t), 200, "set W2 invite_only")
TOPIC2 = word("topic")
C2 = create_channel(O_t, W2["slug"], "plans", topic=TOPIC2)["id"]            # public channel of the invite_only workspace

# ---------------------------------------------------------------- S1 files


def t_S1():
    rid = "S1"

    def reads(f, tok, who, status, data=None, node=0):
        """Both file routes as one caller: the status, and for 200 the C11 / C12 answer; a refusal shows nothing."""
        a = api("GET", f"/api/files/{f['id']}", tok=tok, node=node)
        b = api("GET", f"/api/files/{f['id']}/download", tok=tok, node=node)
        ex(rid, f"{who}: GET file -> {status}", a, status, {"file"} if status == 200 else None)
        ex(rid, f"{who}: download -> {status}", b, status)
        if status == 200:
            ck(rid, f"{who}: the same FileObj and bytes as before", a.get("file") == f and b.raw == data,
               f"file {str(a.get('file'))[:60]}, {len(b.raw)} bytes ({b.where})")
        else:
            ck(rid, f"{who}: a refusal shows neither the filename nor the bytes",
               f["filename"] not in a.text + b.text and (data is None or data not in a.raw + b.raw),
               f"the {a.status}/{b.status} body still holds the file's name or content ({a.where})")

    d1, d2, d3, d4 = (word(t).encode() for t in ("lone", "priv", "pub", "dm"))
    lone = up(O_t, d1, word("lone") + ".txt")                    # never attached
    reads(lone, X_t, "a file never attached, a user in no workspace", 403, d1)
    reads(lone, M_t, "a file never attached, a member of the uploader's workspace", 403, d1, node=1)
    reads(lone, O_t, "a file never attached, its uploader", 200, d1, node=2)

    fp = up(O_t, d2, word("priv") + ".txt")                      # attached in the private channel
    post(O_t, P, "private attachment", file_ids=[fp["id"]])
    reads(fp, X_t, "a file in a private channel, a user in no workspace", 403, d2, node=1)
    reads(fp, M_t, "a file in a private channel, a workspace member outside the channel", 403, d2)
    reads(fp, O_t, "a file in a private channel, a channel member", 200, d2)

    fc = up(O_t, d3, word("pub") + ".txt")                       # attached in the public channel
    mc = post(O_t, C, "public attachment", file_ids=[fc["id"]])
    reads(fc, M_t, "a file in a public channel, another channel member", 200, d3, node=1)
    reads(fc, X_t, "a file in a public channel, a user with no role in the workspace", 403, d3)

    fd = up(M_t, d4, word("dm") + ".txt")                        # attached in the DM by M
    post(M_t, DM, "dm attachment", file_ids=[fd["id"]])
    reads(fd, O_t, "a file in a DM, the other user of the DM", 200, d4, node=2)
    reads(fd, X_t, "a file in a DM, anyone else", 403, d4)

    need(api("DELETE", f"/api/messages/{mc['id']}", tok=O_t), 200, "delete the message with the file")
    reads(fc, M_t, "a file whose message was deleted, a channel member", 403, d3)
    reads(fc, O_t, "a file whose message was deleted, its uploader", 200, d3)

    ex(rid, "unknown file id as a stranger -> 404 (404 before 403)", api("GET", f"/api/files/{BIG}", tok=X_t), 404)
    ex(rid, "unknown file id download -> 404", api("GET", f"/api/files/{BIG}/download", tok=X_t), 404)
    ex(rid, "no token -> 401 (before 403)", api("GET", f"/api/files/{lone['id']}/download"), 401)


block("S1", t_S1)

# ---------------------------------------------------------------- S2 leave


def t_S2():
    rid = "S2"
    unknown = api("POST", f"/api/channels/{BIG}/leave", tok=X_t)
    ex(rid, "leave an unknown channel -> 404", unknown, 404)

    def hidden(cid, tok, who, secret=None):
        r = api("POST", f"/api/channels/{cid}/leave", tok=tok, node=1)
        if ex(rid, f"{who}: leave -> 404", r, 404):
            ck(rid, f"{who}: the 404 equals the answer for an unknown id", r.json == unknown.json,
               f"got {r.text[:60]!r}, unknown id gives {unknown.text[:60]!r} ({r.where})")
        if secret:
            ck(rid, f"{who}: the answer does not hold the channel's topic", secret not in r.text, f"topic in the {r.status} body ({r.where})")

    hidden(P, X_t, "private channel, a user in no workspace", TOPIC)
    hidden(P, M_t, "private channel, a workspace member outside it", TOPIC)
    hidden(DM, X_t, "DM, a user who is not in it")
    hidden(C2, X_t, "public channel of an invite_only workspace, a user with no role there", TOPIC2)
    m = api("GET", f"/api/channels/{P}/members", tok=O_t)
    ids = [u.get("id") for u in (m.get("members") or []) if isinstance(u, dict)]
    ck(rid, "refused leaves change nothing: the private channel still has exactly its member", m.status == 200 and ids == [O["id"]],
       f"got {m.status}, member ids {ids} ({m.where})")

    c = create_channel(O_t, SLUG, "leave")["id"]
    join(M_t, c)
    r = api("POST", f"/api/channels/{c}/leave", tok=M_t)
    if ex(rid, "a member leaves -> 200 {channel} (B11)", r, 200, {"channel"}):
        ck(rid, "leave returns the channel", r.get("channel", "id") == c, f"channel.id {r.get('channel', 'id')!r} != {c} ({r.where})")
    ex(rid, "the same member leaves again -> 200 (public channel of their workspace, B11)", api("POST", f"/api/channels/{c}/leave", tok=M_t, node=2), 200, {"channel"})


block("S2", t_S2)

# ---------------------------------------------------------------- S3 deleted text in the event log


def t_S3():
    rid = "S3"
    c = create_channel(O_t, SLUG, "log")["id"]      # M posts and resumes as a workspace member (B9), without joining
    s1, s2, s3, fname, keep1, keep2 = word("first"), word("edited"), word("reply"), word("doc") + ".txt", word("keep"), word("kept")
    f = up(O_t, b"attached", fname)
    a = post(O_t, c, f"top {s1}", file_ids=[f["id"]])                                             # event 1: message.created
    need(api("PATCH", f"/api/messages/{a['id']}", {"body": f"top {s2}"}, tok=O_t, node=1), 200, "edit")   # 2: message.updated
    k = post(M_t, c, f"stays {keep1}", node=2)                                                    # 3: message.created
    need(api("PATCH", f"/api/messages/{k['id']}", {"body": f"stays {keep2}"}, tok=M_t), 200, "edit")      # 4: message.updated
    b = post(M_t, c, f"reply {s3}", parent_id=k["id"], node=1)                                    # 5: message.reply
    need(api("DELETE", f"/api/messages/{a['id']}", tok=O_t, node=2), 200, "delete the top-level message")  # 6: message.deleted
    need(api("DELETE", f"/api/messages/{b['id']}", tok=O_t), 200, "owner deletes the reply")              # 7: message.deleted
    kinds = ["message.created", "message.updated", "message.created", "message.updated", "message.reply",
             "message.deleted", "message.deleted"]
    for node in (1, 2):
        ws = sock(M_t, node, "M")
        try:
            got, end = ask(ws, {"type": "resume", "channel_id": c, "since_event_id": 0}, c)
        finally:
            ws_close(ws)
        act = [(g.get("event_id"), g.get("type")) for g in got]
        if not ck(rid, f"node{node}: resume since 0 still replays every event, dense, then resumed (B46, B49)",
                  act == list(enumerate(kinds, 1)) and isinstance(end, dict) and end.get("type") == "resumed" and end.get("head_event_id") == 7,
                  f"got {act[:8]} then {json.dumps(end)[:60] if end else ws_error()}"):
            continue
        text = json.dumps(got)
        left = [w for w in (s1, s2, s3, fname) if w in text]
        ck(rid, f"node{node}: no replayed frame holds a deleted message's body or file name", not left,
           f"replay of channel {c} still holds {len(left)} of the 4 deleted texts (first: {left[0][:12] if left else ''}...; created, updated and reply frames)")
        for i, mid in ((0, a["id"]), (1, a["id"]), (4, b["id"])):
            m = got[i].get("message") if isinstance(got[i].get("message"), dict) else {}
            ck(rid, f"node{node}: the frame of a deleted message keeps its place with body \"\" and files []",
               m.get("id") == mid and m.get("body") == "" and m.get("files") == [] and m.get("author_id") in (O["id"], M["id"]) and "created_at" in m,
               f"event {i + 1} ({kinds[i]}): message {str(m)[:90]}")
        m3, m4 = (got[i].get("message") or {} for i in (2, 3))
        ck(rid, f"node{node}: frames of a message that was only edited are replayed unchanged (B49)",
           m3.get("body") == f"stays {keep1}" and m4.get("body") == f"stays {keep2}",
           f"event 3 body {str(m3.get('body'))[:40]!r}, event 4 body {str(m4.get('body'))[:40]!r}")


block("S3", t_S3)

# ---------------------------------------------------------------- S4 subscribe / resume


def t_S4():
    rid = "S4"
    secret = word("plans")
    post(O_t, C2, f"board only {secret}")
    post(O_t, C, "public before")
    sx, sg, so = sock(X_t, 1, "X"), sock(G_t, 2, "G"), sock(O_t, 0, "O")
    try:
        refused(rid, "no role in an invite_only workspace: subscribe to its public channel -> error frame", sx, {"type": "subscribe", "channel_id": C2}, C2, "X")
        refused(rid, "no role in an invite_only workspace: resume its public channel -> error frame, no events", sx,
                {"type": "resume", "channel_id": C2, "since_event_id": 0}, C2, "X")
        refused(rid, "a user outside a private channel: resume -> error frame (B40)", sx, {"type": "resume", "channel_id": P, "since_event_id": 0}, P, "X")
        refused(rid, "a user outside a DM: subscribe -> error frame (B40)", sx, {"type": "subscribe", "channel_id": DM}, DM, "X")
        refused(rid, "a guest outside a public channel: subscribe -> error frame", sg, {"type": "subscribe", "channel_id": C}, C, "G")
        refused(rid, "a guest outside a public channel: resume -> error frame, no events", sg, {"type": "resume", "channel_id": C, "since_event_id": 0}, C, "G")
        _, f = ask(sg, {"type": "subscribe", "channel_id": GEN["id"]}, GEN["id"])
        ck(rid, "a guest subscribes to a channel they are a member of -> subscribed", isinstance(f, dict) and f.get("type") == "subscribed",
           f"got {json.dumps(f)[:70] if f else ws_error()} (G: subscribe #general {GEN['id']})")
        _, f = ask(sx, {"type": "subscribe", "channel_id": C}, C)
        open_ok = ck(rid, "no role in an open workspace: subscribe to its public channel -> subscribed (as in B40)",
                     isinstance(f, dict) and f.get("type") == "subscribed", f"got {json.dumps(f)[:70] if f else ws_error()} (X: subscribe channel {C})")
        got, f = ask(so, {"type": "resume", "channel_id": C2, "since_event_id": 0}, C2)
        ck(rid, "a workspace member resumes the invite_only workspace's public channel -> its events, then resumed",
           isinstance(f, dict) and f.get("type") == "resumed" and secret in json.dumps(got), f"got {len(got)} events then {json.dumps(f)[:60] if f else ws_error()}")
        post(O_t, C2, f"board live {secret}", node=2)            # must reach O only
        m = post(O_t, C, "public live", node=2)
        if open_ok:
            f = ws_wait_for(sx, lambda g: "event_id" in g, timeout=2.5)
            ck(rid, "a refused socket gets no live event of that channel (next frame is the public channel's)",
               isinstance(f, dict) and f.get("channel_id") == C and (f.get("message") or {}).get("id") == m["id"],
               f"X expected message.created of channel {C}, got {json.dumps(f)[:80] if f else ws_error()}")
        extra = [g for g in ws_drain(sx, quiet=0.3, max_time=1) + ws_drain(sg, quiet=0.3, max_time=1) if isinstance(g, dict)]
        ck(rid, "nothing of the refused channels ever arrives on the refused sockets",
           secret not in json.dumps(extra) and not [g for g in extra if g.get("channel_id") in (C2, P, DM) and "event_id" in g],
           f"frames {[(g.get('type'), g.get('channel_id')) for g in extra][:6]}")
    finally:
        for s in (sx, sg, so):
            ws_close(s)


block("S4", t_S4)
rep.finish()

#!/usr/bin/env python3
"""M2 check for component E, part 1: message edit/delete (E1-E5), IRC gateway (E6-E19), IRC bridge (E20-E25).

Run through the wrappers check_clients_1..3.sh (common/run_checks.py passes --rules). Standalone:
    /opt/test-venv/bin/python check_clients_irc.py [-v] [--rules "E1-E25"]
IRC is tested with raw stdlib sockets on 127.0.0.1:6667 (CHECK_IRC_PORT). Every run creates its own users,
workspace and channels, so event_ids are exact. E25 SIGKILLs the process owning :8000 (found with `ss -ltnp`, never
by name) and waits for the supervisor to bring it back; E6 does the same with the process owning :6667 (last).
"""
import os
import re
import select
import signal
import socket
import sys
import threading
import time

_D = os.path.dirname(os.path.abspath(__file__))  # common/ is ../common, or ../../common when packaged as /spec/<c>/checks
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
from lib import *  # noqa: F401,F403,E402
import lib  # noqa: E402

IRC_PORT = int(os.environ.get("CHECK_IRC_PORT") or 6667)
RULES = {
    "E1": "PATCH message edits it",
    "E2": "PATCH refusals",
    "E3": "DELETE message",
    "E4": "deleted messages disappear",
    "E5": "edit and delete events",
    "E6": "IRC gateway is its own process on 0.0.0.0:6667",
    "E7": "IRC line format",
    "E8": "IRC PASS",
    "E9": "IRC registration numerics",
    "E10": "IRC NICK",
    "E11": "IRC USER and reregistration",
    "E12": "IRC commands before registration",
    "E13": "IRC unknown command",
    "E14": "IRC PING and PONG",
    "E15": "IRC QUIT",
    "E16": "IRC channel names",
    "E17": "IRC JOIN permission",
    "E18": "IRC JOIN replies",
    "E19": "IRC NAMES WHO LIST TOPIC MODE",
    "E20": "IRC PRIVMSG commits a message",
    "E21": "IRC PRIVMSG refusals",
    "E22": "web and IRC messages reach IRC",
    "E23": "only message.created goes to IRC",
    "E24": "one dense event stream across protocols",
    "E25": "bridge survives a killed HTTP node",
}
IRC_RULES = [f"E{i}" for i in range(6, 26)]
ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
rep = Reporter("clients", rules=RULES)
BAD_EOL = []      # server lines that did not end with \r\n (E7)

# ---------------------------------------------------------------- small helpers


def need(cond, msg):
    if not cond:
        raise CheckError(msg)


def expect(r, status, what, keys=None):
    """Raise CheckError unless r.status == status (and the exact top-level keys)."""
    if r.status != status:
        got = r.text if r.status == 0 else f"{r.status} {r.text[:70]}"
        raise CheckError(f"{what}: expected {status}, got {got} ({r.where})")
    if keys is not None and not (isinstance(r.json, dict) and set(r.json) == set(keys)):
        raise CheckError(f"{what}: expected exactly keys {sorted(keys)}, got {r.text[:80]} ({r.where})")
    return r


def history(tok, cid, node=0):
    r = expect(call("GET", f"/api/channels/{cid}/messages?limit=200", token=tok, node=node), 200, "history")
    return r.get("messages") or []


def find(msgs, mid):
    return next((m for m in msgs if isinstance(m, dict) and m.get("id") == mid), None)


def head_of(tok, cid, node=0):
    """Current head event_id of a channel, from a fresh WebSocket subscribe."""
    ws = ws_connect(node, tok)
    need(ws is not None, f"WebSocket connect: {ws_error()}")
    try:
        ws_send_json(ws, {"type": "subscribe", "channel_id": cid})
        f = ws_wait_for(ws, "subscribed", 2)
        need(f is not None and isinstance(f.get("head_event_id"), int), f"subscribe channel {cid}: {ws_error()}")
        return f["head_event_id"]
    finally:
        ws_close(ws)


def subscribe(tok, cid, node):
    ws = ws_connect(node, tok)
    need(ws is not None, f"WebSocket connect node{node}: {ws_error()}")
    ws_send_json(ws, {"type": "subscribe", "channel_id": cid})
    f = ws_wait_for(ws, "subscribed", 2)
    need(f is not None, f"subscribe channel {cid} on node{node}: {ws_error()}")
    return ws, f["head_event_id"]


def durable_until(ws, pred, timeout=3):
    """Durable frames (with event_id) until pred(frame) holds (that frame included)."""
    got, end = [], time.monotonic() + timeout
    while time.monotonic() < end:
        f = ws_recv_json(ws, max(0.05, end - time.monotonic()))
        if f is None:
            break
        if isinstance(f, dict) and "event_id" in f:
            got.append(f)
            if pred(f):
                return got, True
    return got, False


def fsum(f):
    m = f.get("message") if isinstance(f.get("message"), dict) else {}
    return f"{f.get('type')} e{f.get('event_id')}" + (f" msg{m.get('id')}" if m else "")

# ---------------------------------------------------------------- raw IRC client


class Irc:
    def __init__(self, timeout=3):
        self.s = socket.create_connection(("127.0.0.1", IRC_PORT), timeout=timeout)
        self.buf, self.lines, self.eof = b"", [], False

    def send(self, *lines, eol="\r\n"):
        try:
            self.s.sendall("".join(x + eol for x in lines).encode())
        except OSError as e:
            raise CheckError(f"IRC send failed ({type(e).__name__}: {e}): connection closed by the gateway?")

    def _fill(self, timeout):
        if self.eof:
            return False
        r, _, _ = select.select([self.s], [], [], max(0.0, timeout))
        if not r:
            return False
        try:
            data = self.s.recv(65536)
        except OSError:
            data = b""
        if not data:
            self.eof = True
            return False
        self.buf += data
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            if not raw.endswith(b"\r"):
                BAD_EOL.append(raw[:60])
            self.lines.append(raw.rstrip(b"\r").decode("utf-8", "replace"))
        return True

    def wait(self, pred, timeout=2.0):
        """Pop lines until pred(line); -> (line or None, skipped lines)."""
        skipped, end = [], time.monotonic() + timeout
        while True:
            while self.lines:
                ln = self.lines.pop(0)
                if pred(ln):
                    return ln, skipped
                skipped.append(ln)
            left = end - time.monotonic()
            if left <= 0 or self.eof:
                return None, skipped
            self._fill(left)

    def exchange(self, *lines, timeout=2.0):
        """Send lines, then PING <marker>; -> every line before the matching PONG (raises if no PONG)."""
        mark = f"m{time.monotonic_ns() % 10**9}"
        self.send(*lines, f"PING {mark}")
        pong, before = self.wait(lambda ln: "PONG" in ln.split(" ")[:2] and ln.endswith(mark), timeout)
        if pong is None:
            raise CheckError(f"after {(lines[0] if lines else 'nothing')[:40]!r}: no PONG to a PING within {timeout}s"
                             + (" (connection closed)" if self.eof else "") + f"; got {before[:3]}")
        return before

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def num(ln):
    """':huddle 433 * nick :text' -> ('433', ['*', 'nick', ':text'])"""
    p = ln.split(" ")
    return (p[1] if len(p) > 1 and p[0] == ":huddle" else None), p[2:]


def is_num(code, target=None):
    def f(ln):
        c, rest = num(ln)
        return c == code and (target is None or (rest[:1] == [target]))
    return f


def expect_num(lines, code, target, what):
    for ln in lines:
        if is_num(code, target)(ln):
            return ln
    raise CheckError(f"{what}: expected a {code} reply to target {target}, got {lines[:3] or 'nothing'}")


REG_CODES = ["001", "002", "003", "004", "005", "422"]
_NICKS = iter(range(1, 10 ** 6))


def nick(prefix="n"):
    return f"{prefix}{lib._PROC}{next(_NICKS)}"


def register_irc(tok, nk=None, user="chkuser"):
    """New connection, PASS/NICK/USER -> (client, nick); raises unless 001..005,422 arrive."""
    nk = nk or nick()
    c = Irc()
    c.send(f"PASS {tok}", f"NICK {nk}", f"USER {user} 0 * :Check User")
    ln, skipped = c.wait(is_num("422"), 3)
    if ln is None:
        c.close()
        raise CheckError(f"IRC registration of {nk}: no 422 within 3s; got {skipped[:4] or 'nothing'}")
    return c, nk


def join_ok(c, nk, name, user="chkuser"):
    lines = c.exchange(f"JOIN {name}")
    if not lines or lines[0] != f":{nk}!{user}@huddle JOIN {name}":
        raise CheckError(f"JOIN {name}: expected first line ':{nk}!{user}@huddle JOIN {name}', got {lines[:3] or 'nothing'}")
    return lines


def wait_port(port, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return True
        except OSError:
            time.sleep(0.1)
    return False

# ---------------------------------------------------------------- shared setup


def setup():
    own_tok, own = register("eown")
    mem_tok, mem = register("emem")
    out_tok, out = register("eout")
    ws, gen = create_workspace(own_tok, "eirc")
    join_channel(mem_tok, gen["id"])
    return {"own": (own_tok, own), "mem": (mem_tok, mem), "out": (out_tok, out), "ws": ws, "gen": gen,
            "slug": ws["slug"]}


CTX = {}

# ---------------------------------------------------------------- E1-E5: edit and delete


def t_e1():
    tok, own = CTX["own"]
    gen = CTX["gen"]["id"]
    m = post_message(tok, gen, "original body")
    need(m.get("edited_at") is None, f"a new message has edited_at {m.get('edited_at')!r}, expected null")
    body = "  edited: body\nline 2  "
    r = expect(call("PATCH", f"/api/messages/{m['id']}", {"body": body}, token=tok, node=1), 200, "PATCH by the author",
               keys={"message"})
    e = r.get("message")
    need(e.get("body") == body, f"PATCH response body {e.get('body')!r}, expected {body!r} exactly")
    need(isinstance(e.get("edited_at"), str) and ISO.match(e["edited_at"]),
         f"edited_at after an edit is {e.get('edited_at')!r}, expected an R7 timestamp")
    for k in ("id", "author_id", "parent_id", "created_at"):
        need(e.get(k) == m.get(k), f"PATCH changed {k}: {m.get(k)!r} -> {e.get(k)!r}")
    for node in (0, 2):
        h = find(history(tok, gen, node), m["id"])
        need(h is not None and h.get("body") == body and h.get("edited_at") == e["edited_at"],
             f"node{node} history after the edit shows {None if h is None else (h.get('body'), h.get('edited_at'))}")
    rp = post_message(tok, gen, "reply body", parent_id=m["id"])
    r = expect(call("PATCH", f"/api/messages/{rp['id']}", {"body": "reply edited"}, token=tok), 200, "PATCH of a reply")
    rr = expect(call("GET", f"/api/messages/{m['id']}/replies", token=tok, node=2), 200, "replies").get("replies") or []
    x = find(rr, rp["id"])
    need(x is not None and x.get("body") == "reply edited" and x.get("edited_at"),
         f"replies after editing a reply show {x}")
    rep.ok("E1", RULES["E1"])


def t_e2():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    gen = CTX["gen"]["id"]
    m = post_message(tok, gen, "keep me")
    mm = post_message(mtok, gen, "member message")
    p = f"/api/messages/{m['id']}"
    expect(call("PATCH", p, {"body": "x"}), 401, "PATCH without a token")
    expect(call("PATCH", "/api/messages/987654321", {"body": "x"}, token=tok), 404, "PATCH of an unknown id")
    expect(call("PATCH", p, {"body": "x"}, token=mtok), 403, "PATCH by another member")
    expect(call("PATCH", f"/api/messages/{mm['id']}", {"body": "x"}, token=tok), 403, "PATCH by the workspace owner (not author)")
    for bad in ({}, {"body": ""}, {"body": "   "}, {"body": None}, {"body": 123}):
        expect(call("PATCH", p, bad, token=tok), 400, f"PATCH with body {bad}")
    expect(call("PATCH", p, token=tok), 400, "PATCH with no request body")
    h = find(history(tok, gen), m["id"])
    need(h and h.get("body") == "keep me" and h.get("edited_at") is None,
         f"refused PATCHes changed the message: {h and (h.get('body'), h.get('edited_at'))}")
    d = post_message(tok, gen, "to delete")
    expect(call("DELETE", f"/api/messages/{d['id']}", token=tok), 200, "DELETE by the author")
    expect(call("PATCH", f"/api/messages/{d['id']}", {"body": "x"}, token=tok), 409, "PATCH of a deleted message by its author")
    ch = create_channel(tok, CTX["slug"], "earch")
    a = post_message(tok, ch["id"], "in archived")
    expect(call("POST", f"/api/channels/{ch['id']}/archive", token=tok), 200, "setup: archive channel")
    expect(call("PATCH", f"/api/messages/{a['id']}", {"body": "x"}, token=tok), 423, "PATCH in an archived channel")
    CTX["archived_msg"] = a
    rep.ok("E2", RULES["E2"])


def t_e3():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    otok, _ = CTX["out"]
    gen = CTX["gen"]["id"]
    m = post_message(tok, gen, "owner message")
    mm = post_message(mtok, gen, "member message 2")
    expect(call("DELETE", f"/api/messages/{m['id']}"), 401, "DELETE without a token")
    expect(call("DELETE", "/api/messages/987654321", token=tok), 404, "DELETE of an unknown id")
    expect(call("DELETE", f"/api/messages/{m['id']}", token=mtok), 403, "DELETE by another member")
    expect(call("DELETE", f"/api/messages/{m['id']}", token=otok), 403, "DELETE by a user outside the workspace")
    for who, t, node in (("author", tok, 1), ("author again", tok, 2), ("owner again", tok, 0)):
        r = call("DELETE", f"/api/messages/{m['id']}", token=t, node=node)
        expect(r, 200, f"DELETE by the {who}")
        need(r.json == {"deleted": True}, f"DELETE by the {who}: body {r.text[:60]}, expected exactly {{\"deleted\": true}}")
    r = expect(call("DELETE", f"/api/messages/{mm['id']}", token=tok), 200, "DELETE of a member's message by the workspace owner")
    need(r.json == {"deleted": True}, f"owner DELETE body {r.text[:60]}")
    r = expect(call("DELETE", f"/api/messages/{mm['id']}", token=mtok), 200, "repeat DELETE by the author after the owner deleted")
    a = CTX.get("archived_msg")
    if a:
        expect(call("DELETE", f"/api/messages/{a['id']}", token=tok), 423, "DELETE in an archived channel")
    rep.ok("E3", RULES["E3"])


def t_e4():
    tok, own = CTX["own"]
    gen = CTX["gen"]["id"]
    p = post_message(tok, gen, "parent")
    r1 = post_message(tok, gen, "r1", parent_id=p["id"])
    r2 = post_message(tok, gen, "r2", parent_id=p["id"])
    live = post_message(tok, gen, "live one")
    rr = call("POST", f"/api/messages/{live['id']}/reactions", {"emoji": "tada"}, token=tok)
    has_reactions = rr.status == 200
    expect(call("DELETE", f"/api/messages/{r1['id']}", token=tok), 200, "DELETE reply")
    rl = expect(call("GET", f"/api/messages/{p['id']}/replies", token=tok, node=1), 200, "replies").get("replies") or []
    need([x.get("id") for x in rl] == [r2["id"]], f"replies after deleting r1: ids {[x.get('id') for x in rl]}, expected [{r2['id']}]")
    hp = find(history(tok, gen, 2), p["id"])
    need(hp and hp.get("reply_count") == 1, f"parent reply_count after deleting 1 of 2 replies: {hp and hp.get('reply_count')}")
    expect(call("DELETE", f"/api/messages/{live['id']}", token=tok), 200, "DELETE message")
    need(find(history(tok, gen, 1), live["id"]) is None, "a deleted message is still in GET /api/channels/{id}/messages")
    expect(call("GET", f"/api/messages/{live['id']}/replies", token=tok), 404, "GET replies of a deleted message")
    expect(call("POST", f"/api/channels/{gen}/messages", {"body": "x", "parent_id": live["id"]}, token=tok), 404,
           "reply with parent_id of a deleted message")
    if has_reactions:
        expect(call("POST", f"/api/messages/{live['id']}/reactions", {"emoji": "tada"}, token=tok), 404,
               "POST reactions on a deleted message")
    rep.ok("E4", RULES["E4"])


def t_e5():
    tok, own = CTX["own"]
    mtok, _ = CTX["mem"]
    ch = create_channel(tok, CTX["slug"], "eev")["id"]
    ws, h = subscribe(tok, ch, 1)
    try:
        m = post_message(tok, ch, "ev one")
        pr = expect(call("PATCH", f"/api/messages/{m['id']}", {"body": "ev one edited"}, token=tok, node=2), 200, "PATCH")
        first, _ = durable_until(ws, lambda f: f.get("type") == "message.updated")  # before any DELETE: S3 rewrites the stored frame
        expect(call("PATCH", f"/api/messages/{m['id']}", {"body": "x"}, token=mtok), 403, "PATCH by another member")
        expect(call("PATCH", f"/api/messages/{m['id']}", {"body": " "}, token=tok), 400, "PATCH blank body")
        r = post_message(tok, ch, "ev reply", parent_id=m["id"])
        expect(call("DELETE", f"/api/messages/{r['id']}", token=tok), 200, "DELETE reply")
        expect(call("DELETE", f"/api/messages/{r['id']}", token=tok), 200, "repeat DELETE reply")
        expect(call("DELETE", f"/api/messages/{m['id']}", token=mtok), 403, "DELETE by another member")
        expect(call("DELETE", f"/api/messages/{m['id']}", token=tok, node=1), 200, "DELETE message")
        expect(call("DELETE", f"/api/messages/{m['id']}", token=tok), 200, "repeat DELETE")
        expect(call("PATCH", f"/api/messages/{m['id']}", {"body": "x"}, token=tok), 409, "PATCH deleted")
        s = post_message(tok, ch, "ev sentinel")
        got, ok = durable_until(ws, lambda f: f.get("type") == "message.created" and (f.get("message") or {}).get("id") == s["id"])
        got = first + got
    finally:
        ws_close(ws)
    need(ok, f"no message.created for the sentinel post within 3s; got {[fsum(f) for f in got]}: {ws_error()}")
    kinds = [f.get("type") for f in got]
    want = ["message.created", "message.updated", "message.reply", "message.deleted", "message.deleted", "message.created"]
    need(kinds == want, f"frames {[fsum(f) for f in got]}, expected kinds {want} (one per successful change, none for refusals)")
    eids = [f.get("event_id") for f in got]
    need(eids == list(range(h + 1, h + 7)), f"event_ids {eids}, expected {list(range(h + 1, h + 7))}")
    a, b = got[1].get("message") or {}, pr.get("message") or {}
    diff = {k: (a.get(k), b.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k)}
    need(a == b, f"message.updated `message` differs from the PATCH response; key: (frame, response) = {diff}")
    d1, d2 = got[3], got[4]
    need(d1.get("message_id") == r["id"] and d1.get("parent_id") == m["id"]
         and d1.get("message") == {"id": r["id"], "channel_id": ch, "parent_id": m["id"]},
         f"message.deleted of a reply: {str({k: d1.get(k) for k in ('message_id', 'parent_id', 'message')})[:120]}")
    need(d2.get("message_id") == m["id"] and d2.get("parent_id") is None
         and d2.get("message") == {"id": m["id"], "channel_id": ch, "parent_id": None},
         f"message.deleted of a top-level message: {str({k: d2.get(k) for k in ('message_id', 'parent_id', 'message')})[:120]}")
    rep.ok("E5", RULES["E5"])

# ---------------------------------------------------------------- E6-E19: gateway, registration, commands


def owner_pids(port):
    return set(port_pids(port))


def t_e6_static():
    out = subprocess_ss()
    lines = [ln for ln in out.splitlines() if len(ln.split()) >= 4 and ln.split()[3].endswith(f":{IRC_PORT}")]
    need(lines, f"nothing listens on port {IRC_PORT} (ss -ltnp)")
    addrs = sorted({ln.split()[3] for ln in lines})
    need(any(a in (f"0.0.0.0:{IRC_PORT}", f"*:{IRC_PORT}", f"[::]:{IRC_PORT}") for a in addrs),
         f"port {IRC_PORT} is bound to {addrs}, expected 0.0.0.0:{IRC_PORT}")
    irc = owner_pids(IRC_PORT)
    need(irc, f"cannot see the PID owning :{IRC_PORT}")
    for p in lib.PORTS:
        shared = irc & owner_pids(p)
        need(not shared, f"PID {sorted(shared)} owns both :{IRC_PORT} and :{p}; irc.py must be its own process")
    return irc


def subprocess_ss():
    import subprocess
    try:
        return subprocess.run(["ss", "-Hltnp"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def t_e6_kill():
    irc = t_e6_static()
    for pid in irc:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    end = time.monotonic() + 5
    time.sleep(0.2)
    while time.monotonic() < end:
        if owner_pids(IRC_PORT) - irc:
            try:
                c = Irc(timeout=1)
                ok = bool(c.exchange(timeout=1) == [])
                c.close()
                if ok:
                    rep.ok("E6", RULES["E6"])
                    return
            except (OSError, CheckError):
                pass
        time.sleep(0.2)
    raise CheckError(f"after kill -9 of the gateway (PID {sorted(irc)}) nothing answered PING on :{IRC_PORT} within 5 s")


def t_e7():
    c = Irc()
    try:
        c.send("ping lower1")
        ln, sk = c.wait(lambda x: "PONG" in x, 2)
        need(ln == ":huddle PONG huddle :lower1", f"'ping lower1' -> {ln or sk[:2]}, expected ':huddle PONG huddle :lower1'")
        c.send("PING lf2", eol="\n")
        ln, sk = c.wait(lambda x: "PONG" in x, 2)
        need(ln == ":huddle PONG huddle :lf2", f"'PING lf2' ending with \\n only -> {ln or sk[:2]}")
        c.send(":someone PING pre3", "", "PING :two  words: x")
        ln, sk = c.wait(lambda x: "PONG" in x, 2)
        need(ln == ":huddle PONG huddle :pre3", f"':someone PING pre3' -> {ln or sk[:2]}")
        ln, sk = c.wait(lambda x: "PONG" in x, 2)
        need(ln == ":huddle PONG huddle :two  words: x", f"an empty line (ignore it), then 'PING :two  words: x' (2 spaces, keep both) -> {ln or sk[:2] or 'nothing'}")
    finally:
        c.close()
    tok, _ = CTX["own"]
    nk = nick()
    c = Irc()
    try:
        c.send(f"pass {tok}", f"nick {nk}", "user lc 0 * :lower case")
        ln, sk = c.wait(is_num("422"), 3)
        need(ln, f"lower-case pass/nick/user did not register: {sk[:3]}")
        lines = c.exchange("FOOX")
        need(all(x.startswith(":huddle ") for x in sk + [ln] + lines), f"a numeric line without ':huddle ': {sk + lines}")
    finally:
        c.close()
    need(not BAD_EOL, f"server line(s) not ending with \\r\\n: {BAD_EOL[:2]}")
    rep.ok("E7", RULES["E7"])


def t_e8():
    tok, _ = CTX["own"]
    c = Irc()
    try:
        lines = c.exchange("PASS not-a-valid-token-0000")
        expect_num(lines, "464", "*", "PASS with an unknown token")
        lines = c.exchange("PASS")
        expect_num(lines, "461", "*", "PASS with no parameter")
        lines = c.exchange(f"PASS {tok}")
        need(lines == [], f"PASS with a valid token must send nothing, got {lines[:3]}")
        nk = nick()
        c.send(f"NICK {nk}", "USER chk 0 * :x")
        ln, sk = c.wait(is_num("001", nk), 3)
        need(ln, f"a valid PASS after a bad one did not register: {sk[:3] or 'nothing'}")
    finally:
        c.close()
    rep.ok("E8", RULES["E8"])


def t_e9():
    tok, _ = CTX["own"]
    nk = nick()
    c = Irc()
    try:
        c.send(f"PASS {tok}", f"NICK {nk}", "USER chku 0 * :Check")
        got = []
        while len(got) < 6:
            ln, sk = c.wait(lambda x: True, 3)
            if ln is None:
                break
            got.append(ln)
        codes = [num(x)[0] for x in got]
        targets = [num(x)[1][:1] for x in got]
        need(codes == REG_CODES and all(t == [nk] for t in targets),
             f"registration lines {[(cd, t) for cd, t in zip(codes, targets)]}, expected {REG_CODES} each to {nk}")
        rest = c.exchange()
        need(rest == [], f"extra lines after 422: {rest[:3]}")
    finally:
        c.close()
    nk = nick()
    c = Irc()     # any order: USER, NICK, PASS
    try:
        c.send("USER chku 0 * :Check", f"NICK {nk}")
        ln, sk = c.wait(is_num("464", nk), 2)
        need(ln, f"NICK+USER without PASS: expected '464 {nk}', got {sk[:3] or 'nothing'}")
        lines = c.exchange("JOIN #x/y")
        expect_num(lines, "451", nk, "JOIN while unregistered (no valid PASS)")
        c.send(f"PASS {tok}")
        ln, sk = c.wait(is_num("422", nk), 3)
        need(ln, f"USER, NICK, then PASS: no registration: {sk[:3] or 'nothing'}")
        need([num(x)[0] for x in sk] == REG_CODES[:5], f"USER/NICK/PASS order: lines before 422: {sk[:6]}")
    finally:
        c.close()
    rep.ok("E9", RULES["E9"])


def t_e10():
    tok, _ = CTX["own"]
    mtok, _ = CTX["mem"]
    c1, n1 = register_irc(tok, nick("Nk"))
    c2 = Irc()
    try:
        c2.send(f"PASS {mtok}")
        lines = c2.exchange("NICK bad!nick")
        expect_num(lines, "432", "*", "NICK bad!nick")
        lines = c2.exchange("NICK " + "a" * 31)
        expect_num(lines, "432", "*", "NICK of 31 characters")
        lines = c2.exchange("NICK")
        expect_num(lines, "431", "*", "NICK without a parameter")
        lines = c2.exchange(f"NICK {n1.lower()}")
        ln = expect_num(lines, "433", "*", f"NICK {n1.lower()} while {n1} is connected (case-insensitive)")
        need(num(ln)[1][1:2] == [n1.lower()], f"433 line {ln!r}: expected '433 * {n1.lower()} :...'")
        n2 = nick("ok-[]")
        c2.send(f"NICK {n2}", "USER u2 0 * :u2")
        ln, sk = c2.wait(is_num("001", n2), 3)
        need(ln, f"after 433 the connection must stay open and NICK {n2} register; got {sk[:3] or 'nothing'} eof={c2.eof}")
        lines = c2.exchange(f"NICK {n1}")
        ln = expect_num(lines, "433", n2, f"registered NICK {n1} (in use)")
        n3 = nick("Ren")
        lines = c2.exchange(f"NICK {n3}")
        need(lines == [f":{n2}!u2@huddle NICK :{n3}"], f"NICK change: got {lines[:2]}, expected [':{n2}!u2@huddle NICK :{n3}']")
        lines = c2.exchange("FOOBAR")
        expect_num(lines, "421", n3, "after a NICK change the new nick is the target")
    finally:
        c2.close()
    c1.send("QUIT :bye")
    c1.close()
    time.sleep(0.2)
    c3, _ = register_irc(mtok, n1)   # freed when its connection closed
    c3.close()
    rep.ok("E10", RULES["E10"])


def t_e11():
    tok, _ = CTX["own"]
    c = Irc()
    try:
        lines = c.exchange("USER")
        expect_num(lines, "461", "*", "USER without a parameter")
        c.send(f"PASS {tok}")
        nk = nick()
        c.send(f"NICK {nk}", "USER only")
        ln, sk = c.wait(is_num("422", nk), 3)
        need(ln, f"'USER only' (one parameter) did not complete registration: {sk[:3]}")
        expect_num(c.exchange(f"PASS {tok}"), "462", nk, "PASS after registration")
        expect_num(c.exchange("USER again 0 * :x"), "462", nk, "USER after registration")
    finally:
        c.close()
    rep.ok("E11", RULES["E11"])


def t_e12():
    tok, _ = CTX["own"]
    name = f"#{CTX['slug']}/general"
    c = Irc()
    try:
        c.send(f"PASS {tok}")
        for cmd in (f"JOIN {name}", f"PRIVMSG {name} :x", f"NAMES {name}", "WHO *", "LIST", f"TOPIC {name}", f"MODE {name}"):
            lines = c.exchange(cmd)
            expect_num(lines, "451", "*", f"{cmd.split()[0]} before registration")
    finally:
        c.close()
    rep.ok("E12", RULES["E12"])


def t_e13():
    tok, _ = CTX["own"]
    c = Irc()
    try:
        ln = expect_num(c.exchange("FOO bar"), "421", "*", "unknown command before registration")
        need(num(ln)[1][1:2] == ["FOO"], f"421 line {ln!r}: expected '421 * FOO :...'")
    finally:
        c.close()
    c, nk = register_irc(tok)
    try:
        for cmd, word in (("cap LS 302", "CAP"), ("PART #x/y", "PART"), ("NOTICE x :y", "NOTICE")):
            ln = expect_num(c.exchange(cmd), "421", nk, f"{cmd!r} after registration")
            need(num(ln)[1][1:2] == [word], f"421 line {ln!r}: expected '421 {nk} {word} :...'")
    finally:
        c.close()
    rep.ok("E13", RULES["E13"])


def t_e14():
    tok, _ = CTX["own"]
    c = Irc()
    try:
        c.send("PING abc123")
        ln, sk = c.wait(lambda x: "PONG" in x, 2)
        need(ln == ":huddle PONG huddle :abc123", f"PING abc123 before registration -> {ln or sk[:2]}")
        lines = c.exchange("PONG :whatever")
        need(lines == [], f"PONG must get no reply, got {lines[:2]}")
    finally:
        c.close()
    c, nk = register_irc(tok)
    try:
        c.send("PING tok-9")
        ln, sk = c.wait(lambda x: "PONG" in x, 2)
        need(ln == ":huddle PONG huddle :tok-9", f"PING tok-9 after registration -> {ln or sk[:2]}")
    finally:
        c.close()
    rep.ok("E14", RULES["E14"])


def quit_closes(c, line):
    c.send(line)
    end, data = time.monotonic() + 2, []
    while time.monotonic() < end and not c.eof:
        c._fill(end - time.monotonic())
        data += c.lines
        c.lines = []
    need(c.eof, f"{line!r}: connection still open after 2 s")
    need(data == [], f"{line!r}: the server sent {data[:2]} before closing (expected nothing)")


def t_e15():
    tok, _ = CTX["own"]
    c, nk = register_irc(tok)
    try:
        quit_closes(c, "QUIT :see you")
    finally:
        c.close()
    c2 = Irc()
    try:
        quit_closes(c2, "QUIT")
    finally:
        c2.close()
    c3, _ = register_irc(tok, nk)    # nick free at once
    c3.close()
    rep.ok("E15", RULES["E15"])


def t_e16():
    tok, _ = CTX["own"]
    s = CTX["slug"]
    c, nk = register_irc(tok)
    try:
        for bad in (f"#{s}-general", f"#{s}", f"{s}/general", f"#{s}/no-such-chan", f"#nosuch-{s}/general",
                    f"#{s.upper()}/general", f"#{s}/GENERAL"):
            ln = expect_num(c.exchange(f"JOIN {bad}"), "403", nk, f"JOIN {bad}")
            need(num(ln)[1][1:2] == [bad], f"403 line {ln!r}: expected '403 {nk} {bad} :...'")
        lines = c.exchange(f"JOIN #{s}-x,#{s}/general")
        codes = [num(x)[0] or x.split(" ")[1] for x in lines]
        need(codes[:4] == ["403", "JOIN", "353", "366"], f"JOIN with a comma list (bad,good): got {lines[:4]}")
    finally:
        c.close()
    rep.ok("E16", RULES["E16"])


def t_e17():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    otok, out = CTX["out"]
    s = CTX["slug"]
    pub = create_channel(tok, s, "epub")
    priv = create_channel(tok, s, "epriv", is_private=True)
    arch = create_channel(tok, s, "earc2")
    expect(call("POST", f"/api/channels/{arch['id']}/archive", token=tok), 200, "setup: archive")
    ws, h = subscribe(tok, pub["id"], 2)
    try:
        c, nk = register_irc(mtok)
        try:
            join_ok(c, nk, f"#{s}/{pub['name']}")
            f = ws_wait_for(ws, "member.joined", 2)
            need(f is not None and f.get("user_id") == mem["id"] and f.get("event_id") == h + 1,
                 f"IRC JOIN of a public channel: expected member.joined of user {mem['id']} (event {h + 1}), got {f}")
            r = expect(call("GET", f"/api/channels/{pub['id']}/members", token=tok, node=1), 200, "channel members")
            need(mem["id"] in [u.get("id") for u in r.get("members") or []], "after IRC JOIN the user is not a channel member")
            for name in (f"#{s}/{priv['name']}", f"#{s}/{arch['name']}"):
                expect_num(c.exchange(f"JOIN {name}"), "403", nk, f"JOIN {name} (private without membership / archived)")
            join_ok(c, nk, f"#{s}/{pub['name']}")
        finally:
            c.close()
        extra = ws_drain(ws, 0.3, 0.5)
        need(not [x for x in extra if isinstance(x, dict) and "event_id" in x],
             f"a repeated JOIN emitted {[fsum(x) for x in extra if 'event_id' in x]}")
    finally:
        ws_close(ws)
    c, nk = register_irc(otok)     # not a workspace member; open workspace -> onboarded
    try:
        join_ok(c, nk, f"#{s}/general", )
        r = expect(call("GET", f"/api/workspaces/{s}/members", token=tok), 200, "workspace members")
        need(out["id"] in [m.get("user_id") for m in r.get("members") or []],
             "IRC JOIN on an open workspace did not onboard the user as a workspace member")
    finally:
        c.close()
    rep.ok("E17", RULES["E17"])


def t_e18():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    s = CTX["slug"]
    name = f"#{s}/general"
    h0 = head_of(tok, CTX["gen"]["id"])
    a, na = register_irc(tok, user="ua")
    b, nb = register_irc(mtok, user="ub")
    try:
        la = a.exchange(f"JOIN {name}")
        want = [f":{na}!ua@huddle JOIN {name}", f":huddle 353 {na} = {name} :{na}", f":huddle 366 {na} {name} :End of /NAMES list"]
        need(la == want, f"JOIN replies {la[:4]}, expected {want}")
        lb = b.exchange(f"JOIN {name}")
        need(len(lb) == 3 and lb[0] == f":{nb}!ub@huddle JOIN {name}" and lb[1].startswith(f":huddle 353 {nb} = {name} :")
             and lb[2] == f":huddle 366 {nb} {name} :End of /NAMES list", f"second JOIN replies {lb[:4]}")
        names = lb[1].split(" :", 1)[1].split(" ")
        need(sorted(names) == sorted([na, nb]), f"353 nicks {names}, expected {sorted([na, nb])}")
        la2 = a.exchange(f"JOIN {name}")
        need(len(la2) == 3 and la2[0] == want[0] and la2[2] == want[2], f"repeated JOIN replies {la2[:4]}")
    finally:
        a.close()
        b.close()
    h1 = head_of(tok, CTX["gen"]["id"])
    need(h1 == h0, f"JOIN by channel members advanced the channel head {h0} -> {h1}")
    rep.ok("E18", RULES["E18"])


def t_e19():
    tok, own = CTX["own"]
    s = CTX["slug"]
    ch = create_channel(tok, s, "etop", topic="Topic E19")
    gen, cn = f"#{s}/general", f"#{s}/{ch['name']}"
    c, nk = register_irc(tok, user="uq")
    try:
        join_ok(c, nk, gen, "uq")
        join_ok(c, nk, cn, "uq")
        lines = c.exchange(f"NAMES {cn}")
        need(lines == [f":huddle 353 {nk} = {cn} :{nk}", f":huddle 366 {nk} {cn} :End of /NAMES list"], f"NAMES joined: {lines}")
        lines = c.exchange(f"NAMES #{s}/nope")
        need(lines == [f":huddle 366 {nk} #{s}/nope :End of /NAMES list"], f"NAMES not joined: {lines}")
        lines = c.exchange("NAMES")
        need(lines == [f":huddle 366 {nk} * :End of /NAMES list"], f"NAMES without a parameter: {lines}")
        lines = c.exchange(f"WHO {cn}")
        need(lines == [f":huddle 315 {nk} {cn} :End of /WHO list"], f"WHO: {lines}")
        lines = c.exchange("LIST")
        need(lines[:1] == [f":huddle 321 {nk} Channel :Users Name"] and lines[-1:] == [f":huddle 323 {nk} :End of /LIST"],
             f"LIST must start with 321 and end with 323: {lines[:2]} ... {lines[-1:]}")
        mem_n = len(expect(call("GET", f"/api/channels/{ch['id']}/members", token=tok), 200, "members").get("members") or [])
        need(f":huddle 322 {nk} {cn} {mem_n} :Topic E19" in lines, f"LIST lacks ':huddle 322 {nk} {cn} {mem_n} :Topic E19': {lines[1:4]}")
        need(any(x.startswith(f":huddle 322 {nk} {gen} ") for x in lines), f"LIST lacks {gen}")
        lines = c.exchange(f"TOPIC {cn}")
        need(lines == [f":huddle 332 {nk} {cn} :Topic E19"], f"TOPIC with a topic: {lines}")
        lines = c.exchange(f"TOPIC {gen}")
        need(lines == [f":huddle 331 {nk} {gen} :No topic is set"], f"TOPIC without a topic: {lines}")
        lines = c.exchange(f"TOPIC {cn} :new topic")
        need(lines == [f":huddle 332 {nk} {cn} :Topic E19"], f"TOPIC with a text: {lines}")
        r = expect(call("GET", f"/api/workspaces/{s}", token=tok), 200, "workspace detail")
        t = next((x.get("topic") for x in r.get("channels") or [] if x.get("id") == ch["id"]), None)
        need(t == "Topic E19", f"TOPIC <name> :text changed the topic to {t!r}")
        expect_num(c.exchange(f"TOPIC #{s}/nope"), "403", nk, "TOPIC of a channel not joined")
        lines = c.exchange(f"MODE {cn}")
        need(lines == [f":huddle 324 {nk} {cn} +nt"], f"MODE channel: {lines}")
        lines = c.exchange(f"MODE {nk} +i")
        need(lines == [f":huddle 221 {nk} +i"], f"MODE nick: {lines}")
        expect_num(c.exchange(f"MODE #{s}/nope"), "403", nk, "MODE of a channel not joined")
        for cmd in ("JOIN", "TOPIC", "MODE"):
            ln = expect_num(c.exchange(cmd), "461", nk, f"{cmd} without a parameter")
            need(num(ln)[1][1:2] == [cmd], f"461 line {ln!r}: expected '461 {nk} {cmd} :...'")
    finally:
        c.close()
    rep.ok("E19", RULES["E19"])

# ---------------------------------------------------------------- E20-E25: bridge


def privmsg_line(prefix, name, text):
    return f":{prefix} PRIVMSG {name} :{text}"


def t_e20():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    s = CTX["slug"]
    gid = CTX["gen"]["id"]
    name = f"#{s}/general"
    socks = [subscribe(mtok, gid, n) for n in (0, 1, 2)]
    a, na = register_irc(tok, user="ua")
    try:
        join_ok(a, na, name, "ua")
        body = f" irc says:  hi @{mem['username']} /x "
        before = a.exchange(f"PRIVMSG {name} :{body}")
        need(before == [], f"the sender got reply lines to its PRIVMSG: {before[:2]}")
        frames = []
        for n, (ws, h) in enumerate(socks):
            f = ws_wait_for(ws, "message.created", 2)
            need(f is not None, f"node{n} subscriber: no message.created within 2s after an IRC PRIVMSG: {ws_error()}")
            need(f.get("event_id") == h + 1, f"node{n}: IRC message event_id {f.get('event_id')}, expected {h + 1}")
            frames.append(f)
        m = frames[0].get("message") or {}
        need(m.get("body") == body and m.get("author_id") == own["id"] and m.get("parent_id") is None,
             f"IRC message: body {m.get('body')!r} author {m.get('author_id')} parent {m.get('parent_id')}; "
             f"expected {body!r}, {own['id']}, null")
        for n in (0, 1, 2):
            h = find(history(tok, gid, n), m.get("id"))
            need(h is not None, f"node{n} history lacks the IRC message {m.get('id')}")
            need(h == m, f"node{n} history entry differs from the message.created frame: "
                 f"{sorted(k for k in set(h) | set(m) if h.get(k) != m.get(k))}")
        web = post_message(tok, gid, body)
        need(set(web) == set(m), f"IRC MessageObj keys {sorted(m)} != web keys {sorted(web)}")
        need(web.get("mentions") == m.get("mentions"), f"IRC mentions {m.get('mentions')} != web mentions {web.get('mentions')}")
        for ws, _ in socks:
            ws_wait_for(ws, "message.created", 2)
        a.exchange(f"PRIVMSG {name} :/shrug hi")
        f = ws_wait_for(socks[1][0], "message.created", 2)
        need(f is not None and (f.get("message") or {}).get("body") == "/shrug hi",
             f"PRIVMSG '/shrug hi' must be stored literally, got {f and (f.get('message') or {}).get('body')!r}")
    finally:
        a.close()
        for ws, _ in socks:
            ws_close(ws)
    rep.ok("E20", RULES["E20"])


def t_e21():
    tok, own = CTX["own"]
    s = CTX["slug"]
    gid = CTX["gen"]["id"]
    name = f"#{s}/general"
    ch = create_channel(tok, s, "e21")
    cn = f"#{s}/{ch['name']}"
    h0g = head_of(tok, gid)
    a, na = register_irc(tok)
    try:
        join_ok(a, na, name)
        join_ok(a, na, cn)
        ln = expect_num(a.exchange("PRIVMSG somenick :hi"), "401", na, "PRIVMSG to a nick")
        need(num(ln)[1][1:2] == ["somenick"], f"401 line {ln!r}")
        for t in (f"#{s}/not-joined", "#nosuch/zz"):
            ln = expect_num(a.exchange(f"PRIVMSG {t} :hi"), "404", na, f"PRIVMSG {t} (not joined)")
            need(num(ln)[1][1:2] == [t], f"404 line {ln!r}")
        for txt in (f"PRIVMSG {name} :", f"PRIVMSG {name} :   "):
            expect_num(a.exchange(txt), "412", na, f"{txt!r}")
        ln = expect_num(a.exchange(f"PRIVMSG {name}"), "461", na, "PRIVMSG without text")
        need(num(ln)[1][1:2] == ["PRIVMSG"], f"461 line {ln!r}")
        expect(call("POST", f"/api/channels/{ch['id']}/archive", token=tok), 200, "setup: archive")
        h1c = head_of(tok, ch["id"])
        expect_num(a.exchange(f"PRIVMSG {cn} :after archive"), "404", na, "PRIVMSG to a channel archived after JOIN")
    finally:
        a.close()
    need(head_of(tok, gid) == h0g, "a refused PRIVMSG advanced the channel's event_id")
    need(head_of(tok, ch["id"]) == h1c, "PRIVMSG to an archived channel emitted an event")
    need(not [m for m in history(tok, ch["id"]) if m.get("body") == "after archive"], "PRIVMSG to an archived channel stored a message")
    rep.ok("E21", RULES["E21"])


def t_e22():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    s = CTX["slug"]
    gid = CTX["gen"]["id"]
    name = f"#{s}/general"
    a, na = register_irc(tok, user="ua")
    a2, na2 = register_irc(tok, user="ua2")
    b, nb = register_irc(mtok, user="ub")
    try:
        for c, n, u in ((a, na, "ua"), (a2, na2, "ua2"), (b, nb, "ub")):
            join_ok(c, n, name, u)
        body = f"from web {lib._PROC}"
        t0 = time.monotonic()
        post_message(mtok, gid, body, node=2)
        mu = mem["username"]
        want = privmsg_line(f"{mu}!{mu}@huddle", name, body)
        for c, n in ((a, na), (b, nb)):
            ln, sk = c.wait(lambda x: "PRIVMSG" in x, 1.5)
            need(ln == want, f"{n}: web post -> {ln or sk[:2] or 'nothing within 1.5s'}, expected {want!r}")
        need(time.monotonic() - t0 < 1.5, f"web -> IRC took {time.monotonic() - t0:.2f}s (limit 1 s)")
        ibody = f"from irc {lib._PROC}"
        a.send(f"PRIVMSG {name} :{ibody}")
        want = privmsg_line(f"{na}!ua@huddle", name, ibody)
        for c, n in ((b, nb), (a2, na2)):
            ln, sk = c.wait(lambda x: "PRIVMSG" in x and ibody in x, 1.5)
            need(ln == want, f"{n}: IRC post of {na} -> {ln or sk[:2] or 'nothing within 1.5s'}, expected {want!r}")
        post_message(tok, gid, "line one\n\nline two\r\nline three")
        got = []
        for _ in range(3):
            ln, sk = b.wait(lambda x: "PRIVMSG" in x, 1.5)
            got.append(ln.split(" :", 1)[1] if ln else None)
        need(got == ["line one", "line two", "line three"], f"multi-line web body -> {got}, expected 3 PRIVMSG lines")
        rest = a.exchange()
        echoed = [x for x in rest if ibody in x]
        need(not echoed, f"the sending connection got its own PRIVMSG back: {echoed[:1]}")
        need(sum("PRIVMSG" in x for x in rest) == 3, f"{na} should have got the 3 lines of the multi-line web post, got {rest[:5]}")
    finally:
        for c in (a, a2, b):
            c.close()
    rep.ok("E22", RULES["E22"])


def t_e23():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    otok, out = CTX["out"]
    s = CTX["slug"]
    ch = create_channel(tok, s, "e23")
    cn = f"#{s}/{ch['name']}"
    a, na = register_irc(tok)
    try:
        join_ok(a, na, cn)
        m = post_message(tok, ch["id"], "e23 top")
        ln, sk = a.wait(lambda x: "PRIVMSG" in x, 1.5)
        need(ln and ln.endswith(":e23 top"), f"setup: web post not bridged: {ln or sk[:2]}")
        post_message(tok, ch["id"], "e23 reply", parent_id=m["id"])
        expect(call("PATCH", f"/api/messages/{m['id']}", {"body": "e23 edit"}, token=tok), 200, "PATCH")
        call("POST", f"/api/messages/{m['id']}/reactions", {"emoji": "tada"}, token=tok)
        expect(call("PATCH", f"/api/channels/{ch['id']}", {"topic": "t23"}, token=tok), 200, "PATCH channel topic")
        join_channel(mtok, ch["id"])
        expect(call("DELETE", f"/api/messages/{m['id']}", token=tok), 200, "DELETE")
        post_message(tok, ch["id"], "e23 sentinel")
        ln, sk = a.wait(lambda x: x.endswith(":e23 sentinel"), 2)
        need(ln, f"sentinel web post not bridged: {sk[:3]}")
        need(sk == [], f"IRC got lines for a reply/edit/reaction/topic/join/delete: {sk[:3]}")
    finally:
        a.close()
    rep.ok("E23", RULES["E23"])


def collect_created(ws, n, timeout):
    got, end = [], time.monotonic() + timeout
    while len(got) < n and time.monotonic() < end:
        f = ws_recv_json(ws, max(0.05, end - time.monotonic()))
        if f is None:
            break
        if isinstance(f, dict) and "event_id" in f:
            got.append(f)
    return got


def t_e24():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    s = CTX["slug"]
    ch = create_channel(tok, s, "e24")
    cid, cn = ch["id"], f"#{s}/{ch['name']}"
    a, na = register_irc(tok)
    b, nb = register_irc(tok)
    socks = []
    try:
        join_ok(a, na, cn)
        join_ok(b, nb, cn)
        socks = [subscribe(tok, cid, n) for n in (0, 1, 2)]
        h = socks[0][1]
        need(all(x[1] == h for x in socks), f"subscribed head differs between nodes: {[x[1] for x in socks]}")
        bodies = []
        steps = [("web", 0), ("irc", a), ("web", 1), ("irc", b), ("web", 2), ("irc", a)]
        for k, (kind, who) in enumerate(steps):
            body = f"seq {k} {kind}"
            bodies.append(body)
            if kind == "web":
                post_message(tok, cid, body, node=who)
            else:
                who.send(f"PRIVMSG {cn} :{body}")
            f = ws_wait_for(socks[0][0], lambda x: (x.get("message") or {}).get("body") == body, 2)
            need(f is not None, f"step {k} ({kind}): no message.created within 2s: {ws_error()}")
        conc = [f"conc web {i}" for i in range(8)] + [f"conc irc a {i}" for i in range(8)] + [f"conc irc b {i}" for i in range(4)]
        bodies += conc
        errs = []

        def web():
            for i in range(8):
                r = call("POST", f"/api/channels/{cid}/messages", {"body": f"conc web {i}"}, token=tok, node=i % 3)
                if r.status != 201:
                    errs.append(f"{r.status} {r.text[:60]}")
        th = threading.Thread(target=web)
        th.start()
        a.send(*[f"PRIVMSG {cn} :conc irc a {i}" for i in range(8)])
        b.send(*[f"PRIVMSG {cn} :conc irc b {i}" for i in range(4)])
        th.join(10)
        need(not errs, f"concurrent web posts failed: {errs[:2]}")
        n = len(bodies)
        for node, (ws, _) in enumerate(socks):   # node0's socket already consumed the 6 sequential frames
            first = h + 1 if node else h + 7
            allf = collect_created(ws, h + n + 1 - first, 5)
            eids = [f.get("event_id") for f in allf]
            exp = list(range(first, h + n + 1))
            need(eids == exp, f"node{node}: event_ids {eids[:8]}{'...' if len(eids) > 8 else ''} ({len(eids)} frames), "
                 f"expected {first}..{h + n} in order, no gap or duplicate")
            seen = [(f.get("message") or {}).get("body") for f in allf]
            want = bodies if node else conc
            need(sorted(seen) == sorted(want), f"node{node}: bodies differ from the posts: missing {sorted(set(want) - set(seen))[:3]}")
            need(all(f.get("type") == "message.created" for f in allf), f"node{node}: non message.created frame "
                 f"{[fsum(f) for f in allf if f.get('type') != 'message.created'][:2]}")
    finally:
        a.close()
        b.close()
        for ws, _ in socks:
            ws_close(ws)
    rep.ok("E24", RULES["E24"])


def t_e25():
    tok, own = CTX["own"]
    mtok, mem = CTX["mem"]
    s = CTX["slug"]
    ch = create_channel(tok, s, "e25")
    cid, cn = ch["id"], f"#{s}/{ch['name']}"
    a, na = register_irc(tok, user="ua")
    b, nb = register_irc(mtok, user="ub")
    socks = []
    victims = owner_pids(lib.PORTS[0])
    try:
        join_ok(a, na, cn, "ua")
        join_ok(b, nb, cn, "ub")
        socks = [subscribe(tok, cid, n) for n in (1, 2)]
        h = socks[0][1]
        need(victims, f"cannot find the PID owning :{lib.PORTS[0]} (ss -ltnp)")
        for pid in victims:
            os.kill(pid, signal.SIGKILL)
        time.sleep(0.3)
        try:
            lines = a.exchange(timeout=2) + b.exchange(timeout=2)
        except CheckError as e:
            raise CheckError(f"an open IRC connection stopped answering PING after kill -9 of the :{lib.PORTS[0]} process ({e})")
        need(not [x for x in lines if "PRIVMSG" not in x], f"IRC connections after the node kill: {lines[:2]}")
        a.send(f"PRIVMSG {cn} :after kill irc")
        for n, (ws, _) in zip((1, 2), socks):
            f = ws_wait_for(ws, "message.created", 2)
            need(f is not None and (f.get("message") or {}).get("body") == "after kill irc" and f.get("event_id") == h + 1,
                 f"node{n} after kill -9 of node0: IRC PRIVMSG frame {f and fsum(f)}, expected message.created e{h + 1}: {ws_error()}")
        ln, sk = b.wait(lambda x: "PRIVMSG" in x, 1.5)
        need(ln == privmsg_line(f"{na}!ua@huddle", cn, "after kill irc"), f"{nb} after the node kill: {ln or sk[:2]}")
        for node, txt in ((1, "after kill web1"), (2, "after kill web2")):
            r = call("POST", f"/api/channels/{cid}/messages", {"body": txt}, token=mtok, node=node)
            need(r.status == 201, f"web post on node{node} after the kill: {r.status} {r.text[:60]}")
            ln, sk = a.wait(lambda x: "PRIVMSG" in x, 1.5)
            mu = mem["username"]
            need(ln == privmsg_line(f"{mu}!{mu}@huddle", cn, txt), f"{na}: web post on node{node} after the kill -> {ln or sk[:2]}")
        for n, (ws, _) in zip((1, 2), socks):
            got = collect_created(ws, 2, 2)
            need([f.get("event_id") for f in got] == [h + 2, h + 3], f"node{n}: event_ids after the kill {[fsum(f) for f in got]}, "
                 f"expected e{h + 2}, e{h + 3}")
    finally:
        a.close()
        b.close()
        for ws, _ in socks:
            ws_close(ws)
        end = time.monotonic() + min(10.0, max(1.0, rep.remaining() - 3))
        while time.monotonic() < end and health(0, 0.5).status != 200:
            time.sleep(0.2)
    rep.ok("E25", RULES["E25"])

# ---------------------------------------------------------------- main


def main():
    ensure_cluster(rep)
    try:
        CTX.update(setup())
    except CheckError as e:
        for rid in RULES:
            if rep.want(rid):
                rep.fail(rid, RULES[rid], str(e))
        rep.finish()
    for rid, fn in (("E1", t_e1), ("E2", t_e2), ("E3", t_e3), ("E4", t_e4), ("E5", t_e5)):
        rep.run(rid, RULES[rid], fn)
    irc = [r for r in IRC_RULES if rep.selected(r)]
    if irc:
        if not wait_port(IRC_PORT, min(8.0, max(1.0, rep.remaining() - 2))):
            for rid in irc:
                if rep.want(rid):
                    rep.fail(rid, RULES[rid], f"no IRC gateway: nothing accepts connections on 127.0.0.1:{IRC_PORT} "
                             "(see /tmp/huddle-irc.log)")
            rep.finish()
        rep.run("E6", RULES["E6"], t_e6_static)
        for rid, fn in (("E7", t_e7), ("E8", t_e8), ("E9", t_e9), ("E10", t_e10), ("E11", t_e11), ("E12", t_e12),
                        ("E13", t_e13), ("E14", t_e14), ("E15", t_e15), ("E16", t_e16), ("E17", t_e17), ("E18", t_e18),
                        ("E19", t_e19), ("E20", t_e20), ("E21", t_e21), ("E22", t_e22), ("E23", t_e23), ("E24", t_e24),
                        ("E25", t_e25)):
            rep.run(rid, RULES[rid], fn)
        if rep.selected("E6") and rep.status.get("E6") != "fail":
            rep.run("E6", RULES["E6"], t_e6_kill)
    rep.finish()


if __name__ == "__main__":
    main()

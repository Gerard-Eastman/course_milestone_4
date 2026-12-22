#!/usr/bin/env python3
"""M1 check: WebSocket, durable events, per-channel event_id density, resume / resume.gap (B37-B50) and M0-3.

Standalone:   /opt/test-venv/bin/python checks/channels/check_events.py [-v] [--rules "B37,B41-B46,M0-3"]
From check_channels.py:
    from check_events import run_events, EVENT_RULES
    run_events(rep, ctx)      # rep = the channels Reporter; ctx = dict (optional keys below)

ctx (all optional): "owner" -> (token, user) of a registered user to reuse as the workspace owner.
Everything else (users, workspace, channels, sockets) is created fresh per run, so event_ids are exact.
Default output: FAIL/SKIP lines + RESULT (at most 2 FAIL lines per rule; -v shows PASS lines and every FAIL).
"""
import itertools
import json
import os
import queue
import re
import secrets
import socket
import statistics
import sys
import threading
import time
from urllib.parse import quote

_D = os.path.dirname(os.path.abspath(__file__))  # common/ is ../common, or ../../common when packaged as /spec/<c>/checks
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
from lib import *  # noqa: F401,F403,E402

# CHECK_SCOPE (staged checks): rule ids whose endpoints exist (unset = all). Without B42/B43 (an older, smaller scope) the
# script phase leaves out edits, deletes and reactions; everything else is unchanged.
_SCOPE = parse_rule_spec(os.environ.get("CHECK_SCOPE", ""))


def avail(*rids):
    return _SCOPE is None or all(_SCOPE(r) for r in rids)

EVENT_RULES = {
    "M0-3": "WebSocket rejects a bad token",
    "B37": "WebSocket connect",
    "B38": "Frames and error frames",
    "B39": "subscribe and live delivery",
    "B40": "Who may subscribe",
    "B41": "Durable frame shape and the 11 kinds",
    "B42": "Message events, edit and delete",
    "B43": "Reactions and their events",
    "B44": "Membership and channel events",
    "B45": "What never emits an event",
    "B46": "Dense per-channel event_id",
    "B47": "Density under concurrent writes",
    "B48": "Cross-node fan-out and latency",
    "B49": "resume and replay",
    "B50": "resume.gap",
}

DURABLE = ("message.created", "message.reply", "message.updated", "message.deleted", "reaction.added",
           "reaction.removed", "member.joined", "member.left", "channel.updated", "channel.archived",
           "channel.unarchived")
CONTROL = ("subscribed", "resumed", "resume.gap", "error")
GLOBAL_OK = ("user.updated",)  # contract: profile updates broadcast globally; ignored by every check here
MSG_KEYS = {"id", "channel_id", "author_id", "author", "body", "parent_id", "reply_count", "created_at",
            "edited_at", "files", "reactions", "mentions"}
USER_KEYS = {"id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji"}
CHAN_KEYS = {"id", "workspace_id", "name", "is_private", "is_dm", "topic", "is_archived"}


def isint(v):
    return type(v) is int


def fsum(f):
    """Short text for a frame in FAIL details: 'message.created ch12 e3 msg40'."""
    if not isinstance(f, dict):
        return repr(f)[:60]
    parts = [str(f.get("type"))]
    for k, p in (("channel_id", "ch"), ("event_id", "e"), ("head_event_id", "head "), ("earliest_event_id", "earliest ")):
        if k in f:
            parts.append(f"{p}{f.get(k)!r}")
    m = f.get("message")
    if isinstance(m, dict):
        parts.append(f"msg{m.get('id')}")
    if f.get("type") == "error":
        parts.append(repr(str(f.get("error"))[:40]))
    return " ".join(parts)


def diff(a, b, an="frame", bn="REST"):
    """First differing key of two dicts, for FAIL details."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return f"{an} {str(a)[:50]} vs {bn} {str(b)[:50]}"
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k, "<missing>"), b.get(k, "<missing>")
        if x != y:
            return f"key {k!r}: {an} {str(x)[:45]} vs {bn} {str(y)[:45]}"
    return "equal"


def ids_summary(got, want):
    dup = sorted({x for x in got if got.count(x) > 1})
    miss = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    s = f"{len(got)} frames"
    if got != sorted(got):
        s += ", out of order"
    if dup:
        s += f", duplicated {dup[:5]}"
    if miss:
        s += f", missing {miss[:5]}{'...' if len(miss) > 5 else ''}"
    if extra:
        s += f", unexpected {extra[:5]}"
    return s


def s3_blank(f, gone):
    """M4: the frame of a message deleted later may be replayed with body "" and files [] (S3, security-1.md)."""
    m = f.get("message")
    if f.get("type") == "message.deleted" or not isinstance(m, dict) or m.get("id") not in gone:
        return f
    return dict(f, message=dict(m, body="", files=[]))


def first_mismatch(exp, act):
    for i in range(max(len(exp), len(act))):
        e = exp[i] if i < len(exp) else "nothing"
        a = act[i] if i < len(act) else "nothing"
        if e != a:
            return f"at #{i + 1}: expected {e}, got {a} ({len(act)} frames vs {len(exp)} expected)"
    return "equal"


def durable_problems(f):
    """B41 shape problems of one durable frame (empty list = fine)."""
    p = []
    t = f.get("type")
    if t not in DURABLE:
        p.append(f"type {t!r} is not one of the 11 kinds")
    for k in ("event_id", "channel_id"):
        if not isint(f.get(k)):
            p.append(f"{k}={f.get(k)!r} is not an int")
    if isint(f.get("event_id")) and f["event_id"] < 1:
        p.append("event_id < 1")
    for w in ("data", "payload"):
        if w in f:
            p.append(f"payload wrapped in {w!r}")
    ch = f.get("channel_id")
    if t in ("message.created", "message.reply", "message.updated"):
        m = f.get("message")
        if not isinstance(m, dict):
            p.append("no 'message' object")
        else:
            miss = MSG_KEYS - set(m)
            if miss:
                p.append(f"message lacks {sorted(miss)}")
            if m.get("channel_id") != ch:
                p.append(f"message.channel_id {m.get('channel_id')!r} != channel_id {ch!r}")
            if t == "message.reply" and ("parent_id" not in f or f.get("parent_id") is None
                                         or f.get("parent_id") != m.get("parent_id")):
                p.append(f"message.reply needs top-level parent_id == message.parent_id (got {f.get('parent_id', '<missing>')!r})")
            if t == "message.created" and m.get("parent_id") is not None:
                p.append("message.created for a reply (parent_id set; replies are message.reply)")
    elif t == "message.deleted":
        if not isint(f.get("message_id")):
            p.append("message_id missing or not an int")
        if "parent_id" not in f:
            p.append("no parent_id key")
        m = f.get("message")
        if not isinstance(m, dict) or not {"id", "channel_id", "parent_id"} <= set(m):
            p.append("message must be an object with id, channel_id, parent_id")
        elif m.get("id") != f.get("message_id") or m.get("channel_id") != ch:
            p.append("message.id/channel_id do not match message_id/channel_id")
    elif t in ("reaction.added", "reaction.removed"):
        for k in ("message_id", "user_id"):
            if not isint(f.get(k)):
                p.append(f"{k} missing or not an int")
        if not isinstance(f.get("emoji"), str):
            p.append("emoji missing or not a string")
        if not isinstance(f.get("reactions"), list):
            p.append("reactions missing or not a list")
    elif t in ("member.joined", "member.left"):
        if not isint(f.get("user_id")):
            p.append("user_id missing or not an int")
        u = f.get("user")
        if not isinstance(u, dict):
            p.append("user (UserObj) missing")
        else:
            if USER_KEYS - set(u):
                p.append(f"user lacks {sorted(USER_KEYS - set(u))}")
            if u.get("id") != f.get("user_id"):
                p.append("user.id != user_id")
    elif t in ("channel.updated", "channel.archived", "channel.unarchived"):
        c = f.get("channel")
        if not isinstance(c, dict):
            p.append("channel (ChannelObj) missing")
        else:
            if CHAN_KEYS - set(c):
                p.append(f"channel lacks {sorted(CHAN_KEYS - set(c))}")
            if c.get("id") != ch:
                p.append(f"channel.id {c.get('id')!r} != channel_id {ch!r}")
            if t == "channel.archived" and c.get("is_archived") is not True:
                p.append("channel.archived with channel.is_archived not true")
            if t == "channel.unarchived" and c.get("is_archived") is not False:
                p.append("channel.unarchived with channel.is_archived not false")
    return p


# ---------------------------------------------------------------- handshake (M0-3)

def _raw_handshake(node, token, timeout=3):
    """Stdlib Upgrade request -> (status or None, body bytes, description)."""
    port = PORT_BASE + node
    path = "/api/ws" + ("" if token is None else f"?token={quote(str(token), safe='')}")
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except OSError as e:
        return None, b"", f"connect failed ({type(e).__name__})"
    try:
        s.settimeout(timeout)
        s.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            c = s.recv(4096)
            if not c:
                break
            buf += c
        m = re.match(rb"HTTP/1\.[01] (\d{3})", buf)
        if not m:
            return None, b"", "connection dropped before a status line" if not buf else f"bad status line {buf[:40]!r}"
        code = int(m.group(1))
        if code == 101:
            return 101, b"", "101 Switching Protocols (connection accepted)"
        head, _, body = buf.partition(b"\r\n\r\n")
        cl = re.search(rb"(?im)^content-length:\s*(\d+)", head)
        while cl and len(body) < int(cl.group(1)):
            c = s.recv(4096)
            if not c:
                break
            body += c
        return code, body, f"HTTP {code}"
    except (TimeoutError, socket.timeout):
        return None, b"", f"no status line within {timeout}s"
    except OSError as e:
        return None, b"", f"{type(e).__name__}: {e}"
    finally:
        s.close()


def handshake(node, token, timeout=3):
    """WS handshake with the standard client (websockets.sync.client.connect) -> (status|None, body, description)."""
    try:
        from websockets.sync.client import connect
        import websockets.exceptions as wx
    except Exception:  # noqa: BLE001
        return _raw_handshake(node, token, timeout)
    try:
        # close_timeout only bounds the wait for the server to drop the TCP connection after a refusal
        ws = connect(ws_url(node, token), open_timeout=timeout, close_timeout=0.1)
    except wx.InvalidStatus as e:
        return e.response.status_code, (e.response.body or b""), f"HTTP {e.response.status_code}"
    except TimeoutError:
        return None, b"", f"no handshake answer within {timeout}s"
    except Exception as e:  # noqa: BLE001
        return None, b"", f"handshake failed: {type(e).__name__}: {str(e)[:60]}"
    try:
        ws.close()
    except Exception:  # noqa: BLE001
        pass
    return 101, b"", "101 Switching Protocols (connection accepted)"


def _is_json_obj(body):
    try:
        return isinstance(json.loads(body.decode("utf-8", "replace")), dict)
    except ValueError:
        return False


# ---------------------------------------------------------------- sockets with a reader thread

class Sock:
    """One WS connection. A daemon thread reads frames into a queue with their arrival time, so latency is
    exact and the server is never blocked by an unread socket. next() audits every frame (B38/B39/B41)."""

    def __init__(self, ev, node, token, label):
        self.ev, self.node, self.label = ev, node, label
        self.q = queue.Queue()
        self.subs, self.last, self.resuming = set(), {}, set()
        self.err, self.t, self.dt = "", 0.0, None
        self.closed = None
        self.ws = None
        try:
            from websockets.sync.client import connect
            import websockets.exceptions as wx
        except Exception as e:  # noqa: BLE001
            self.err = f"websockets not importable ({type(e).__name__}); run with /opt/test-venv/bin/python"
            return
        try:
            self.ws = connect(ws_url(node, token), open_timeout=3, close_timeout=1, max_size=None)
        except wx.InvalidStatus as e:
            self.err = f"handshake rejected: HTTP {e.response.status_code} (GET /api/ws on node{node})"
        except Exception as e:  # noqa: BLE001
            self.err = f"connect failed: {type(e).__name__}: {str(e)[:60]} (GET /api/ws on node{node})"
        if self.ws is not None:
            threading.Thread(target=self._reader, daemon=True).start()
        ev.socks.append(self)

    @property
    def ok(self):
        return self.ws is not None

    def _reader(self):
        while True:
            try:
                m = self.ws.recv()
            except Exception as e:  # noqa: BLE001
                rc = getattr(e, "rcvd", None)
                why = (f"connection closed by server (code {getattr(rc, 'code', None)})"
                       if type(e).__name__.startswith("ConnectionClosed") else f"{type(e).__name__}: {e}")
                self.q.put((time.monotonic(), None, why))
                return
            self.q.put((time.monotonic(), m, None))

    def send(self, obj):
        if self.ws is None:
            return False
        try:
            self.ws.send(obj if isinstance(obj, str) else json.dumps(obj))
            return True
        except Exception as e:  # noqa: BLE001
            self.err = f"send failed: {type(e).__name__}"
            return False

    def next(self, timeout):
        """Next frame (dict) except user.updated and already-reported duplicates; None on timeout/close."""
        if self.ws is None:
            return None
        end = time.monotonic() + max(0.0, timeout)
        while True:
            if self.closed:
                self.err = self.closed
                return None
            try:
                t, m, why = self.q.get(timeout=max(0.0, end - time.monotonic()))
            except queue.Empty:
                self.err = f"no frame within {timeout:.1f}s"
                return None
            if m is None:
                self.closed = self.err = why
                return None
            f, dup = self.ev.audit(self, m)
            if f is None or dup or f.get("type") in GLOBAL_OK:
                continue
            self.t = t
            return f

    def subscribe(self, ch, raw=None, expect_ok=True):
        if expect_ok:
            self.subs.add(ch)
        t0 = time.monotonic()
        self.send({"type": "subscribe", "channel_id": ch if raw is None else raw})
        f = self.next(2.0)
        self.dt = (self.t - t0) if f is not None else None
        return f

    def resume(self, ch, since, expect_ok=True):
        if expect_ok:
            self.subs.add(ch)
            self.resuming.add(ch)
            if isint(since) and since >= 0:
                self.last[ch] = since
            else:
                self.last.pop(ch, None)
        return self.send({"type": "resume", "channel_id": ch, "since_event_id": since})

    def until(self, pred, timeout):
        """Frames until pred(frame) -> (frames before, hit or None)."""
        before, end = [], time.monotonic() + timeout
        while True:
            f = self.next(end - time.monotonic())
            if f is None:
                return before, None
            if pred(f):
                return before, f
            before.append(f)

    def collect(self, ch, upto, timeout):
        """Durable frames of channel ch until one has event_id >= upto (others are dropped) -> list."""
        out, end = [], time.monotonic() + timeout
        while True:
            f = self.next(end - time.monotonic())
            if f is None:
                return out
            if f.get("channel_id") == ch and isint(f.get("event_id")):
                out.append(f)
                if f["event_id"] >= upto:
                    return out

    def ping(self, timeout=2):
        try:
            return bool(self.ws.ping().wait(timeout))
        except Exception as e:  # noqa: BLE001
            self.err = f"ping failed: {type(e).__name__}"
            return False

    def close(self):
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- shared state, reporting, audit

class Who:
    def __init__(self, tok, user):
        self.tok, self.user = tok, user
        self.id, self.name = user.get("id"), user.get("username")


class Ev:
    def __init__(self, rep):
        self.rep = rep
        self.cap = None if rep.verbose else int(os.environ.get("CHECK_MAX_FAILS_PER_RULE") or 2)
        self.nfail, self.hidden = {}, {}
        self.socks = []
        self.wto, self.ntimeouts = 2.5, 0
        self.frames = self.durables = 0
        self.cur = None

    # -- reporting (FAIL lines capped per rule; status is FAIL after the first anyway)
    def at(self, rid):
        self.cur = rid
        self.rep.want(rid)  # cooperative deadline check

    def check(self, rid, desc, cond, detail=""):
        if cond:
            self.rep.check(rid, desc, True)
            return True
        n = self.nfail[rid] = self.nfail.get(rid, 0) + 1
        if self.cap is None or n <= self.cap:
            self.rep.fail(rid, desc, detail)
        else:
            self.hidden[rid] = self.hidden.get(rid, 0) + 1
        return False

    def expect(self, rid, desc, r, status, has=None):
        exp = tuple(status) if isinstance(status, (tuple, list)) else (status,)
        if r.status not in exp:
            got = r.text if r.status == 0 else f"{r.status} {r.text[:60]}"
            return self.check(rid, desc, False, f"expected {'/'.join(map(str, exp))}, got {got} ({r.where})")
        if has:
            if not isinstance(r.json, dict) or not set(has) <= set(r.json):
                return self.check(rid, desc, False, f"expected keys {sorted(has)}, got {r.text[:70]!r} ({r.where})")
        return self.check(rid, desc, True)

    def req(self, rid, desc, method, path, body, who, node, status, has=None):
        r = call(method, path, body, token=who.tok if who else None, node=node)
        self.expect(rid, desc, r, status, has)
        return r

    def post(self, rid, who, ch, body, node=0, parent=None):
        b = {"body": body}
        if parent is not None:
            b["parent_id"] = parent
        r = call("POST", f"/api/channels/{ch}/messages", b, token=who.tok, node=node)
        self.expect(rid, "post a message -> 201 {message}", r, 201, has=["message"])
        m = r.get("message")
        return m if r.status == 201 and isinstance(m, dict) else {}

    def timeout(self):
        self.ntimeouts += 1
        if self.ntimeouts >= 3:
            self.wto = 0.7  # frames are not flowing: stop paying 2.5 s per expected frame

    def sock(self, node, who, label):
        return Sock(self, node, who.tok, label)

    def frame_is(self, rid, desc, s, f, typ, ch, eid=None, mid=None):
        m = f.get("message") if isinstance(f, dict) else None
        ok = (isinstance(f, dict) and f.get("type") == typ and f.get("channel_id") == ch
              and (eid is None or f.get("event_id") == eid)
              and (mid is None or (isinstance(m, dict) and m.get("id") == mid)))
        if f is None:
            self.timeout()
        want = f"{typ} ch{ch}" + (f" e{eid}" if eid is not None else "") + (f" msg{mid}" if mid is not None else "")
        return self.check(rid, desc, ok, f"expected {want}, got {fsum(f) if f is not None else 'nothing (' + s.err + ')'} on {s.label}")

    def ack(self, rids, desc, s, f, typ, ch, head=None, within=None):
        """Check a subscribed/resumed frame; returns its head_event_id (or None)."""
        ok = (isinstance(f, dict) and f.get("type") == typ and isint(f.get("channel_id")) and f.get("channel_id") == ch
              and isint(f.get("head_event_id")) and (head is None or f.get("head_event_id") == head))
        hs = head if head is not None else "<int>"
        got = fsum(f) if f is not None else f"nothing ({s.err})"
        for r in (rids if isinstance(rids, (list, tuple)) else [rids]):
            self.check(r, desc, ok, f"expected {{type:{typ}, channel_id:{ch}, head_event_id:{hs}}}, got {got} on {s.label}")
        if ok and within is not None and s.dt is not None:
            self.check("B39", f"{typ} arrives within {within:g}s", s.dt <= within, f"{typ} took {s.dt:.2f}s on {s.label}")
        return f.get("head_event_id") if isinstance(f, dict) and isint(f.get("head_event_id")) else None

    def need_ws(self, socks, rids):
        bad = [s for s in socks if not s.ok]
        if not bad:
            return True
        for r in rids:
            self.check(r, "WebSocket connection needed for this rule", False,
                       f"not tested: {bad[0].label}: {bad[0].err} (see B37)")
        return False

    def audit(self, s, m):
        """B38 frame format, B41 durable shape, B39 subscribed-only / no duplicate / no gap. -> (frame|None, is_dup)."""
        self.frames += 1
        if isinstance(m, bytes):
            self.check("B38", "server frames are text frames", False, f"binary frame ({len(m)} bytes) on {s.label}")
            m = m.decode("utf-8", "replace")
        try:
            f = json.loads(m)
        except ValueError:
            self.check("B38", "each frame is exactly one JSON object", False, f"non-JSON frame on {s.label}: {m[:80]!r}")
            return None, False
        if not isinstance(f, dict) or not isinstance(f.get("type"), str):
            self.check("B38", "each frame is one JSON object with a str 'type'", False,
                       f"got {type(f).__name__} {m[:80]!r} on {s.label} (no batching, no arrays)")
            return (f if isinstance(f, dict) else None), False
        t = f["type"]
        if t in DURABLE or "event_id" in f:
            self.durables += 1
            probs = durable_problems(f)
            if probs:
                self.check("B41", "durable frame has type/event_id/channel_id + the kind's payload", False,
                           f"{fsum(f)} on {s.label}: {'; '.join(probs)}")
            ch, e = f.get("channel_id"), f.get("event_id")
            if isint(ch) and isint(e):
                if ch not in s.subs:
                    self.check("B39", "frames only for channels the socket subscribed to", False,
                               f"{s.label} got {fsum(f)} for channel {ch} it never subscribed to")
                prev = s.last.get(ch)
                rid, ctx = ("B49", "during a resume replay") if ch in s.resuming else ("B39", "live")
                if prev is not None and e <= prev:
                    self.check(rid, "each event arrives once per socket, in event_id order", False,
                               f"{s.label} got {t} event_id {e} after {prev} (channel {ch}, {ctx}): duplicate or out of order")
                    return f, True
                if prev is not None and e != prev + 1:
                    self.check(rid, "every durable event is delivered (no gap)", False,
                               f"{s.label} got event_id {e} right after {prev} (channel {ch}, {ctx}): {e - prev - 1} missing")
                s.last[ch] = e
        elif t in ("subscribed", "resumed") and isint(f.get("channel_id")) and isint(f.get("head_event_id")):
            if t == "resumed" or f["channel_id"] not in s.last:
                s.last[f["channel_id"]] = f["head_event_id"]
            # a repeated subscribe keeps the socket's position: events it has not received yet still arrive once
            if t == "resumed":
                s.resuming.discard(f["channel_id"])
        elif t == "resume.gap" and isint(f.get("channel_id")) and isint(f.get("earliest_event_id")):
            s.last[f["channel_id"]] = f["earliest_event_id"] - 1
        elif t not in CONTROL and t not in GLOBAL_OK:
            self.check("B39", "no frame types outside the contract", False, f"{s.label} got unexpected frame {m[:90]!r}")
        return f, False

    def nxt(self, s, t=1.5):
        """Next frame with an adaptive timeout (shrinks once frames stop flowing)."""
        f = s.next(min(t, self.wto))
        if f is None:
            self.timeout()
        return f

    def close_all(self):
        ths = [threading.Thread(target=s.close, daemon=True) for s in self.socks]
        for t in ths:
            t.start()
        end = time.monotonic() + 2
        for t in ths:
            t.join(max(0.0, end - time.monotonic()))
        self.socks = []


class Seq:
    """Ordered expectations on one socket: every event-emitting step must produce exactly its frame with
    event_id = previous + 1; any other durable frame is blamed on the no-event steps since the last event."""

    def __init__(self, ev, s):
        self.ev, self.s = ev, s
        self.pending, self.head, self.got = [], {}, []

    def noop(self, rid, label):
        self.pending.append((rid, label))

    def expect(self, rid, label, ch, typ):
        ev, s = self.ev, self.s
        wait = ev.wto
        extras, hit, end = [], None, time.monotonic() + wait
        while True:
            f = s.next(end - time.monotonic())
            if f is None:
                break
            durable = f.get("type") in DURABLE or "event_id" in f
            if durable:
                self.got.append(f)
                if isint(f.get("event_id")) and f.get("channel_id") in self.head:
                    if f.get("channel_id") == ch and f.get("type") == typ:
                        hit = f
                        break
                    self.head[f["channel_id"]] = f["event_id"]
                elif f.get("channel_id") == ch and f.get("type") == typ:
                    hit = f
                    break
            extras.append(f)
        blame = self.pending or [(rid, f"{label} (extra frame before its own)")]
        for x in extras:
            for brid in dict.fromkeys(r for r, _ in blame):
                ev.check(brid, "failed and no-op requests emit no event", False,
                         f"unexpected {fsum(x)} on {s.label} after: {', '.join(lb for _, lb in blame)}")
        self.pending = []
        if hit is None:
            ev.timeout()
            ev.check(rid, f"{label} -> one {typ} frame", False,
                     f"no {typ} for channel {ch} within {wait:g}s on {s.label} ({s.err})")
            return None
        e, prev = hit.get("event_id"), self.head.get(ch)
        if prev is not None:
            ev.check("B46", "every committed event advances the channel sequence by exactly 1", e == prev + 1,
                     f"{label}: {typ} has event_id {e!r}, expected {prev + 1} on {s.label}")
        if isint(e):
            self.head[ch] = e
        ev.check(rid, f"{label} -> one {typ} frame", True)
        return hit


# ---------------------------------------------------------------- phases

def phase_handshake(ev, fx):
    # M0-3 WebSocket rejects a bad token: a bogus or missing token is refused before the upgrade with HTTP 401 (403 ok) + JSON body.
    ev.at("M0-3")
    for node, tok in ((0, "bogus" + secrets.token_hex(10)), (1, "bogus" + secrets.token_hex(10)),
                      (2, "bogus" + secrets.token_hex(10)), (0, None)):
        what = "no token" if tok is None else "bogus token"
        st, body, why = handshake(node, tok)
        if ev.check("M0-3", f"{what} refused before the upgrade with 401/403 (node{node})", st in (401, 403),
                    f"expected HTTP 401/403 refusal, got {why} (GET /api/ws{'' if tok is None else '?token=bogus...'} on node{node})"):
            ev.check("M0-3", f"{what} refusal body is a JSON object (node{node})", _is_json_obj(body),
                     f"HTTP {st} body {body[:60]!r} is not a JSON object (GET /api/ws on node{node})")


def phase_live(ev, fx):
    O, V, slug = fx["O"], fx["V"], fx["slug"]
    C = create_channel(O.tok, slug, "evlive")["id"]
    P = create_channel(O.tok, slug, "evpriv", is_private=True)["id"]

    # B37 WebSocket connect: valid token -> 101 on every node, stays open, no unsolicited frame, answers ping, subscribe works.
    ev.at("B37")
    S = [ev.sock(n, O, f"O@node{n}") for n in range(3)]
    for n, s in enumerate(S):
        ev.check("B37", f"valid token -> handshake 101 on node{n}", s.ok, s.err)
    if not ev.need_ws(S, ["B38", "B39", "B40", "B48"]):
        return
    end = time.monotonic() + 0.6
    for n, s in enumerate(S):
        f = s.next(max(0.01, end - time.monotonic()))
        ev.check("B37", f"server sends nothing before the client does (node{n})", f is None,
                 f"unsolicited frame {fsum(f)} right after connect on node{n} (no hello frame allowed)")
    for n, s in enumerate(S):
        ev.check("B37", f"answers a WebSocket ping (node{n})", s.ping(2), f"no pong within 2s on node{n} ({s.err})")

    # B39 subscribe and live delivery: next frame is subscribed{channel_id, head_event_id}; heads equal on all nodes;
    # numeric-string channel_id coerced; no replay of events <= head; every later event once; only subscribed channels.
    ev.at("B39")
    f = S[0].subscribe(C)
    ev.ack(["B37", "B39"], "subscribe -> next frame is subscribed (fresh channel: head 0)", S[0], f, "subscribed", C, 0, within=1.0)
    m1 = ev.post("B39", O, C, "live one", node=0)
    f = S[0].next(ev.wto)
    ev.frame_is("B39", "post -> message.created event_id 1 to the subscriber", S[0], f, "message.created", C, 1, m1.get("id"))
    # B41 durable frame shape: message.created carries the MessageObj identical to the 201 body
    if isinstance(f, dict) and f.get("type") == "message.created":
        ev.check("B41", "message.created 'message' equals the POST 201 message", f.get("message") == m1,
                 f"{diff(f.get('message'), m1)} (channel {C})")
    m2 = ev.post("B39", O, C, "live two", node=1)
    f = S[0].next(ev.wto)
    ev.frame_is("B39", "second post -> event_id 2 (write on node1, subscriber on node0)", S[0], f, "message.created", C, 2, m2.get("id"))
    f = S[1].subscribe(C, raw=str(C))
    ev.ack(["B37", "B39"], "subscribe with numeric-string channel_id -> subscribed, int channel_id, head 2", S[1], f, "subscribed", C, 2, within=1.0)
    f = S[2].subscribe(C)
    ev.ack(["B37", "B39"], "subscribe on node2 after 2 posts -> head_event_id 2 (same on all nodes)", S[2], f, "subscribed", C, 2, within=1.0)

    # B48 cross-node fan-out: a write on node Y reaches subscribers on nodes 0,1,2 within 1 s.
    ev.at("B48")
    e = 2
    for n in range(3):
        t0 = time.monotonic()
        m = ev.post("B48", O, C, f"fan-out via node{n}", node=n)
        e += 1
        for k, s in enumerate(S):
            f = s.next(ev.wto)
            if n == 0 and k > 0:
                ev.frame_is("B39", "subscribe replays nothing: first frame after subscribed(head 2) is event 3", s, f, "message.created", C, 3)
            if ev.frame_is("B48", f"write on node{n} reaches the subscriber on node{k}", s, f, "message.created", C, e, m.get("id")):
                ev.check("B48", f"write on node{n} reaches node{k} within 1s", s.t - t0 <= 1.0,
                         f"frame took {s.t - t0:.2f}s from POST on node{n} to arrival on node{k} (channel {C})")

    # B39: a socket gets no frames for channels it did not subscribe to (post in P, then in C: next frame is C's).
    ev.at("B39")
    ev.post("B39", O, P, "isolation (not subscribed)", node=1)
    m = ev.post("B39", O, C, "after isolation", node=2)
    e += 1
    for s in S:
        ev.frame_is("B39", "no frame for a channel the socket did not subscribe to", s, s.next(ev.wto), "message.created", C, e, m.get("id"))
    # B39: each event exactly once per socket, with subscribe repeated (S0) and a second socket of the same user (S3).
    f = S[0].subscribe(C)
    ev.ack("B39", "repeated subscribe -> subscribed again with the current head", S[0], f, "subscribed", C, e)
    S3 = ev.sock(0, O, "O#2@node0")
    f = S3.subscribe(C)
    ev.ack("B39", "second socket of the same user -> subscribed", S3, f, "subscribed", C, e)
    mids = [ev.post("B39", O, C, f"burst {i}", node=i).get("id") for i in range(3)]
    sentinel = ev.post("B39", O, C, "burst sentinel", node=0).get("id")
    want = list(range(e + 1, e + 5))
    for s in (S[0], S[1], S3, S[2]):
        got = s.collect(C, e + 4, ev.wto + 1)
        ids = [g.get("event_id") for g in got]
        ev.check("B39", "each event exactly once per socket (repeated subscribe, 2 sockets of one user)", ids == want,
                 f"{s.label} got event_ids {ids}, expected {want} (channel {C})")
        # B38 frames: 3 posts back to back -> 3 separate frames, one JSON object each
        if s is S[0]:
            got_m = [(g.get("message") or {}).get("id") for g in got]
            ev.check("B38", "3 posts back to back -> 3 separate frames", got_m == mids + [sentinel],
                     f"{s.label} frame message ids {got_m}, expected {mids + [sentinel]}")
    e += 4
    S3.close()

    # B39: head_event_id counts every durable event, not only messages (2 x PATCH topic -> 2 x channel.updated -> head 2)
    SR = ev.sock(1, O, "O@node1/resub")
    if ev.need_ws([SR], ["B39"]):
        Hc = create_channel(O.tok, slug, "evhead")["id"]
        for n, tp in ((0, "t1"), (2, "t2")):
            ev.check("B39", "PATCH topic -> 200", call("PATCH", f"/api/channels/{Hc}", {"topic": tp}, token=O.tok, node=n).status == 200,
                     f"PATCH /api/channels/{Hc} topic on node{n} did not return 200")
        ev.ack("B39", "head_event_id counts non-message events (2 channel.updated, no messages -> head 2)", SR,
               SR.subscribe(Hc), "subscribed", Hc, 2)
        # B39: a repeated subscribe never resets delivery: POST on node0, re-subscribe on node1 at once, 12 times
        R2c = create_channel(O.tok, slug, "evresub")["id"]
        ev.ack("B39", "subscribe fresh channel -> head 0", SR, SR.subscribe(R2c), "subscribed", R2c, 0)
        for i in range(12):
            ev.post("B39", O, R2c, f"resub {i}", node=0)
            SR.send({"type": "subscribe", "channel_id": R2c})
        ev.post("B39", O, R2c, "resub sentinel", node=2)
        ids = [g.get("event_id") for g in SR.collect(R2c, 13, ev.wto + 1)]
        ev.check("B39", "repeated subscribe does not reset delivery: 12 x (POST node0; re-subscribe node1) -> event_ids 1..13 once each",
                 ids == list(range(1, 14)), f"{SR.label} got event_ids {ids_summary(ids, list(range(1, 14)))} (channel {R2c})")
        SR.close()

    # B40 Who may subscribe: any authenticated user may subscribe to a public channel; a private one needs membership.
    ev.at("B40")
    SV = ev.sock(1, V, "V(outsider)@node1")
    if ev.need_ws([SV], ["B40"]):
        f = SV.subscribe(C)
        ev.ack("B40", "non-member of the workspace subscribes to a public channel -> subscribed", SV, f, "subscribed", C, e)
        f = SV.subscribe(P, expect_ok=False)
        ev.check("B40", "outsider subscribing to a private channel -> error frame",
                 isinstance(f, dict) and f.get("type") == "error" and isinstance(f.get("error"), str),
                 f"expected {{type:error, error:<str>, channel_id:{P}}}, got {fsum(f) if f else SV.err} on {SV.label}")
        if isinstance(f, dict) and f.get("type") == "error":
            # B38: the error frame adds channel_id when it is known
            ev.check("B38", "error frame for a known channel carries channel_id", f.get("channel_id") == P,
                     f"error frame {json.dumps(f)[:90]} lacks channel_id {P}")
        SV.resume(P, 0, expect_ok=False)
        f = ev.nxt(SV)
        ev.check("B40", "outsider resume of a private channel -> error frame",
                 isinstance(f, dict) and f.get("type") == "error",
                 f"expected an error frame, got {fsum(f) if f else SV.err} on {SV.label} (resume channel {P})")
        ev.post("B40", O, P, "private secret", node=0)
        m = ev.post("B40", O, C, "public after secret", node=2)
        e += 1
        ev.frame_is("B40", "refused subscription gets no events (private post, then public: next frame is public)",
                    SV, SV.next(ev.wto), "message.created", C, e, m.get("id"))
        SV.close()
    else:
        ev.post("B40", O, C, "public (keeps the sequence)", node=2)
        e += 1
    for s in S:  # keep the live sockets in sync
        s.collect(C, e, ev.wto)

    # B38 Frames and error frames: bad client messages -> {"type":"error","error":...}; socket stays open, nothing subscribed.
    ev.at("B38")
    SE = ev.sock(2, O, "O@node2/errors")
    if ev.need_ws([SE], ["B38"]):
        cases = [("invalid JSON", "not json"), ("unknown type", {"type": "bogus.kind", "channel_id": C}),
                 ("subscribe without channel_id", {"type": "subscribe"}),
                 ("subscribe with non-int channel_id", {"type": "subscribe", "channel_id": "abc"}),
                 ("subscribe to unknown channel 999999999", {"type": "subscribe", "channel_id": 999999999})]
        for label, msg in cases:
            SE.send(msg)
            f = ev.nxt(SE)
            ev.check("B38", f"{label} -> error frame",
                     isinstance(f, dict) and f.get("type") == "error" and isinstance(f.get("error"), str),
                     f"sent {str(msg)[:50]!r}, expected {{type:error, error:<str>}}, got {fsum(f) if f else SE.err}")
        f = SE.subscribe(C)
        ev.ack("B38", "after error frames the socket is still open: subscribe -> subscribed", SE, f, "subscribed", C, e)
        SE.close()
    for s in S:
        s.close()


def phase_script(ev, fx):
    O, U, V, slug, GEN = fx["O"], fx["U"], fx["V"], fx["slug"], fx["GEN"]
    D = create_channel(O.tok, slug, "evscript")["id"]
    PP = create_channel(O.tok, slug, "evsecret", is_private=True)["id"]
    rids = ["B41", "B42", "B43", "B44", "B45", "B46", "B49"]
    ev.at("B45")
    T = [ev.sock(n, O, f"O@node{n}/script") for n in range(3)]
    if not ev.need_ws(T, rids):
        return
    for s in T:
        # B45: channel creation (and the creator's membership) is silent -> a fresh channel has head 0
        ev.ack("B45", "fresh channel: subscribe -> head_event_id 0", s, s.subscribe(D), "subscribed", D, 0)
    seq = Seq(ev, T[0])
    seq.head[D] = 0
    rot = itertools.cycle((0, 1, 2))
    kinds = []

    def nd():
        return next(rot)

    def emit(rid, label, typ, ch=D):
        f = seq.expect(rid, label, ch, typ)
        if ch == D:
            kinds.append(typ)
        return f if isinstance(f, dict) else {}

    def noop(rid, label, method, path, body, who, status, has=None):
        r = ev.req(rid, f"{label} -> {status}", method, path, body, who, nd(), status, has)
        seq.noop(rid, label)
        return r

    # B42 Message events: post -> message.created; reply -> message.reply only; edit -> message.updated; delete -> message.deleted.
    ev.at("B42")
    r = ev.req("B42", "top-level post -> 201 {message}", "POST", f"/api/channels/{D}/messages", {"body": "script A"}, O, nd(), 201, ["message"])
    A = r.get("message") or {}
    if not isint(A.get("id")):
        raise CheckError(f"setup: post in channel {D} failed: {r.status} {r.text[:60]} ({r.where})")
    f = emit("B42", "top-level post", "message.created")
    if f:
        ev.check("B42", "message.created carries the posted message", (f.get("message") or {}).get("id") == A["id"],
                 f"frame message id {(f.get('message') or {}).get('id')!r} != {A['id']}")
        # B41: message.created 'message' is the full MessageObj identical to the 201 body
        ev.check("B41", "message.created 'message' equals the 201 body", f.get("message") == A, diff(f.get("message"), A))
    r = ev.req("B42", "reply -> 201 {message}", "POST", f"/api/channels/{D}/messages", {"body": "script reply", "parent_id": A["id"]}, O, nd(), 201, ["message"])
    R = r.get("message") or {}
    f = emit("B42", "thread reply", "message.reply")
    if f:
        ev.check("B42", "message.reply carries parent_id and the reply", f.get("parent_id") == A["id"]
                 and (f.get("message") or {}).get("parent_id") == A["id"] and (f.get("message") or {}).get("id") == R.get("id"),
                 f"frame parent_id {f.get('parent_id')!r}, message {fsum(f)}; expected parent {A['id']}, reply {R.get('id')}")
        ev.check("B41", "message.reply 'message' equals the 201 body", f.get("message") == R, diff(f.get("message"), R))
    ev.post("B42", O, D, "script B", node=nd())
    emit("B42", "post after a reply (reply emitted nothing else, e.g. no message.updated of the parent)", "message.created")
    if avail("B42"):   # edits/deletes/reactions exist (B42/B43 in scope)
        r = ev.req("B42", "author edits -> 200 {message}", "PATCH", f"/api/messages/{A['id']}", {"body": "script A edited"}, O, nd(), 200, ["message"])
        Ae = r.get("message") or {}
        ev.check("B42", "edit response has the new body and edited_at set", Ae.get("body") == "script A edited" and Ae.get("edited_at") is not None,
                 f"got body {Ae.get('body')!r}, edited_at {Ae.get('edited_at')!r} ({r.where})")
        f = emit("B42", "edit by the author", "message.updated")
        if f:
            fm = f.get("message") or {}
            ev.check("B42", "message.updated has the new body and edited_at", fm.get("body") == "script A edited" and fm.get("edited_at") is not None,
                     f"frame body {fm.get('body')!r}, edited_at {fm.get('edited_at')!r}")
            ev.check("B41", "message.updated 'message' equals the PATCH 200 body", fm == Ae, diff(fm, Ae))
        noop("B42", "edit by a non-author", "PATCH", f"/api/messages/{A['id']}", {"body": "hijack"}, U, 403)
        noop("B42", "edit with an empty body", "PATCH", f"/api/messages/{A['id']}", {"body": ""}, O, 400)

    # B43 Reactions: first (user, emoji) -> 200 {reactions} + reaction.added; repeat -> 200, no event; remove -> reaction.removed.
    if avail("B43"):   # edits/deletes/reactions exist (B42/B43 in scope)
        ev.at("B43")
        r = ev.req("B43", "react -> 200 {reactions}", "POST", f"/api/messages/{A['id']}/reactions", {"emoji": "thumbsup"}, O, nd(), 200, ["reactions"])
        norm = [{k: it.get(k) for k in ("emoji", "count", "user_ids")} for it in (r.get("reactions") or []) if isinstance(it, dict)]
        want_rx = [{"emoji": "thumbsup", "count": 1, "user_ids": [O.id]}]
        ev.check("B43", "reactions == [{emoji, count:1, user_ids:[me]}]", norm == want_rx, f"got {str(r.get('reactions'))[:90]} ({r.where})")
        f = emit("B43", "first reaction", "reaction.added")
        if f:
            ev.check("B43", "reaction.added carries message_id, emoji, user_id, reactions",
                     f.get("message_id") == A["id"] and f.get("emoji") == "thumbsup" and f.get("user_id") == O.id
                     and f.get("reactions") == r.get("reactions"),
                     f"frame message_id {f.get('message_id')!r} emoji {f.get('emoji')!r} user_id {f.get('user_id')!r} reactions {str(f.get('reactions'))[:50]}")
        noop("B43", "same reaction again", "POST", f"/api/messages/{A['id']}/reactions", {"emoji": "thumbsup"}, O, 200, ["reactions"])
        noop("B43", "reaction with an empty emoji", "POST", f"/api/messages/{A['id']}/reactions", {"emoji": ""}, O, 400)
        noop("B43", "reaction by a workspace outsider", "POST", f"/api/messages/{A['id']}/reactions", {"emoji": "eyes"}, V, 403)
        r = ev.req("B43", "remove reaction -> 200 {reactions}", "DELETE", f"/api/messages/{A['id']}/reactions/thumbsup", None, O, nd(), 200, ["reactions"])
        ev.check("B43", "after removing the only reaction, reactions == []", r.get("reactions") == [], f"got {str(r.get('reactions'))[:80]} ({r.where})")
        f = emit("B43", "remove reaction", "reaction.removed")
        if f:
            ev.check("B43", "reaction.removed carries message_id, emoji, user_id, reactions []",
                     f.get("message_id") == A["id"] and f.get("emoji") == "thumbsup" and f.get("user_id") == O.id and f.get("reactions") == [],
                     f"frame message_id {f.get('message_id')!r} emoji {f.get('emoji')!r} user_id {f.get('user_id')!r} reactions {str(f.get('reactions'))[:50]}")
        noop("B43", "remove a reaction I do not have", "DELETE", f"/api/messages/{A['id']}/reactions/thumbsup", None, O, 200, ["reactions"])

    if avail("B42"):   # edits/deletes/reactions exist (B42/B43 in scope)
        # B42 delete: author or workspace owner -> 200 {"deleted": true} + message.deleted once; repeat 200 silent; others 403; edit after delete 409.
        ev.at("B42")
        r = ev.req("B42", "author deletes the reply -> 200", "DELETE", f"/api/messages/{R.get('id')}", None, O, nd(), 200)
        ev.check("B42", 'delete returns {"deleted": true}', r.get("deleted") is True, f"got {r.text[:60]!r} ({r.where})")
        f = emit("B42", "delete the reply", "message.deleted")
        if f:
            fm = f.get("message") or {}
            ev.check("B42", "message.deleted carries message_id, parent_id, message{id, channel_id, parent_id}",
                     f.get("message_id") == R.get("id") and f.get("parent_id") == A["id"] and fm.get("id") == R.get("id")
                     and fm.get("channel_id") == D and fm.get("parent_id") == A["id"],
                     f"frame message_id {f.get('message_id')!r} parent_id {f.get('parent_id')!r} message {str(fm)[:60]}; reply {R.get('id')}, parent {A['id']}")
        noop("B42", "delete the same message again", "DELETE", f"/api/messages/{R.get('id')}", None, O, 200)
        noop("B42", "edit a deleted message", "PATCH", f"/api/messages/{R.get('id')}", {"body": "zombie"}, O, 409)

    # B44 Membership events: a join that adds a member -> member.joined (auto-onboarding included); no-op join/leave -> nothing.
    ev.at("B44")
    ev.req("B44", "outsider joins a public channel of an open workspace -> 200", "POST", f"/api/channels/{D}/join", None, U, nd(), 200, ["channel"])
    f = emit("B44", "join (auto-onboarding)", "member.joined")
    if f:
        ev.check("B44", "member.joined carries user_id and user of the joiner", f.get("user_id") == U.id and (f.get("user") or {}).get("id") == U.id,
                 f"frame user_id {f.get('user_id')!r}, user.id {(f.get('user') or {}).get('id')!r}; expected {U.id}")
    noop("B44", "join again", "POST", f"/api/channels/{D}/join", None, U, 200)
    ev.at("B42")
    Q = ev.post("B42", U, D, "member message", node=nd())
    emit("B42", "post by a member", "message.created")
    if avail("B42"):   # edits/deletes/reactions exist (B42/B43 in scope)
        noop("B42", "member deletes someone else's message", "DELETE", f"/api/messages/{A['id']}", None, U, 403)
        r = ev.req("B42", "workspace owner deletes a member's message -> 200", "DELETE", f"/api/messages/{Q.get('id')}", None, O, nd(), 200)
        f = emit("B42", "owner deletes a member's message", "message.deleted")
        if f:
            ev.check("B42", "message.deleted for a top-level message: message_id, parent_id null",
                     f.get("message_id") == Q.get("id") and "parent_id" in f and f.get("parent_id") is None,
                     f"frame message_id {f.get('message_id')!r} parent_id {f.get('parent_id', '<missing>')!r}; expected {Q.get('id')}, null")
    ev.at("B44")
    ev.req("B44", "leave -> 200 {channel}", "POST", f"/api/channels/{D}/leave", None, U, nd(), 200, ["channel"])
    f = emit("B44", "leave", "member.left")
    if f:
        ev.check("B44", "member.left carries user_id and user of the leaver", f.get("user_id") == U.id and (f.get("user") or {}).get("id") == U.id,
                 f"frame user_id {f.get('user_id')!r}; expected {U.id}")
    noop("B44", "leave again", "POST", f"/api/channels/{D}/leave", None, U, 200)
    ev.req("B44", "re-join -> 200", "POST", f"/api/channels/{D}/join", None, U, nd(), 200)
    emit("B44", "re-join", "member.joined")
    # B44 channel events: every successful PATCH -> channel.updated; archive/unarchive only on a real state change.
    r = ev.req("B44", "PATCH topic -> 200 {channel}", "PATCH", f"/api/channels/{D}", {"topic": "script topic"}, O, nd(), 200, ["channel"])
    f = emit("B44", "PATCH topic", "channel.updated")
    if f:
        fc = f.get("channel") or {}
        ev.check("B44", "channel.updated carries the channel with the new topic", fc.get("topic") == "script topic" and fc.get("id") == D,
                 f"frame channel {str(fc)[:80]}")
    noop("B44", "PATCH topic of 251 chars", "PATCH", f"/api/channels/{D}", {"topic": "x" * 251}, O, 400)
    ev.req("B44", "archive -> 200", "POST", f"/api/channels/{D}/archive", None, O, nd(), 200, ["channel"])
    f = emit("B44", "archive", "channel.archived")
    if f:
        ev.check("B44", "channel.archived carries channel.is_archived true", (f.get("channel") or {}).get("is_archived") is True, f"frame {str(f.get('channel'))[:80]}")
    noop("B44", "archive again", "POST", f"/api/channels/{D}/archive", None, O, 200)
    # B46: the 11-kind script includes a post that returns 423 and emits nothing
    noop("B46", "post into an archived channel", "POST", f"/api/channels/{D}/messages", {"body": "while archived"}, O, 423)
    if avail("B43"):
        noop("B43", "react in an archived channel", "POST", f"/api/messages/{A['id']}/reactions", {"emoji": "eyes"}, O, 423)
    ev.req("B44", "unarchive -> 200", "POST", f"/api/channels/{D}/unarchive", None, O, nd(), 200, ["channel"])
    f = emit("B44", "unarchive", "channel.unarchived")
    if f:
        ev.check("B44", "channel.unarchived carries channel.is_archived false", (f.get("channel") or {}).get("is_archived") is False, f"frame {str(f.get('channel'))[:80]}")
    noop("B44", "unarchive again", "POST", f"/api/channels/{D}/unarchive", None, O, 200)

    # B45 What never emits an event: failed requests, no-op repeats, pins, read, workspace/invitation/role ops, creation.
    ev.at("B45")
    A2 = ev.post("B45", O, D, "B45 anchor", node=nd())
    emit("B45", "anchor post", "message.created")
    f = T[0].subscribe(GEN)
    hg = ev.ack("B45", "#general of a fresh workspace has head 0 (creation is silent)", T[0], f, "subscribed", GEN, 0)
    seq.head[GEN] = hg if hg is not None else 0
    # group 1: channel-level failed requests, pins, read, repeated joins (then a sentinel post)
    noop("B45", "empty-body post", "POST", f"/api/channels/{D}/messages", {"body": ""}, O, 400)
    noop("B45", "non-member post in a private channel", "POST", f"/api/channels/{PP}/messages", {"body": "nope"}, U, 403)
    noop("B45", "post to unknown channel", "POST", "/api/channels/999999999/messages", {"body": "nope"}, O, 404)
    for label, method, path, body, who in (
            ("pin", "POST", f"/api/messages/{A2.get('id')}/pin", None, O),
            ("unpin", "DELETE", f"/api/messages/{A2.get('id')}/pin", None, O),
            ("POST /read", "POST", f"/api/channels/{D}/read", {"last_read_event_id": seq.head.get(D, 0)}, O),
            ("creator re-joins", "POST", f"/api/channels/{D}/join", None, O),
            ("creator re-joins #general", "POST", f"/api/channels/{GEN}/join", None, O)):
        call(method, path, body, token=who.tok, node=nd())  # statuses belong to other rules; only events matter here
        seq.noop("B45", label)
    ev.post("B45", O, D, "B45 between groups", node=nd())
    emit("B45", "post after failed requests, pin/unpin, read, repeated joins", "message.created")
    # group 2: workspace-level operations (then sentinel posts in the channel and in #general)
    for label, method, path, body, who in (
            ("PATCH workspace name", "PATCH", f"/api/workspaces/{slug}", {"name": "Events renamed"}, O),
            ("role change to admin", "PATCH", f"/api/workspaces/{slug}/members/{U.id}", {"role": "admin"}, O),
            ("role change back to member", "PATCH", f"/api/workspaces/{slug}/members/{U.id}", {"role": "member"}, O)):
        call(method, path, body, token=who.tok, node=nd())
        seq.noop("B45", label)
    inv = call("POST", f"/api/workspaces/{slug}/invitations", {}, token=O.tok, node=nd())
    code = inv.get("invitation", "code")
    if code:
        call("POST", f"/api/invitations/{quote(str(code), safe='')}/accept", token=V.tok, node=nd())
    inv2 = call("POST", f"/api/workspaces/{slug}/invitations", {}, token=O.tok, node=nd())
    if inv2.get("invitation", "code"):
        call("DELETE", f"/api/workspaces/{slug}/invitations/{quote(str(inv2.get('invitation', 'code')), safe='')}", token=O.tok, node=nd())
    seq.noop("B45", "invitation create+accept+revoke")
    try:
        create_channel(O.tok, slug, "evextra", node=nd())
    except CheckError:
        pass  # channel creation status is B1's business; only its (absent) events matter here
    seq.noop("B45", "channel creation")
    ev.post("B45", O, D, "B45 after no-ops", node=nd())
    emit("B45", "post after workspace PATCH, role changes, invitations, channel creation", "message.created")
    ev.post("B45", O, GEN, "general after no-ops", node=nd())
    f = emit("B45", "first post in #general after workspace-level no-ops", "message.created", ch=GEN)
    if f:
        ev.check("B45", "#general first event is head+1", f.get("event_id") == (hg or 0) + 1, f"#general event_id {f.get('event_id')!r}, expected {(hg or 0) + 1}")

    # B46 Dense per-channel event_id: the mixed script on 3 nodes gives exactly 1..n with the kinds in request order.
    ev.at("B46")
    gotD = [g for g in seq.got if g.get("channel_id") == D]
    act = [(g.get("event_id"), g.get("type")) for g in gotD]
    exp = [(i + 1, t) for i, t in enumerate(kinds)]
    ev.check("B46", f"mixed script across nodes -> exactly event_ids 1..{len(exp)} with the expected kinds", act == exp, first_mismatch(exp, act))
    lastD = act[-1][0] if act and isint(act[-1][0]) else len(exp)
    # B46/B48: the same sequence (and the same frames) is observed on all three nodes
    for s in T[1:]:
        lst = s.collect(D, lastD, ev.wto + 1)
        ok = [(g.get("event_id"), g.get("type")) for g in lst] == act
        ev.check("B48", f"subscriber on node{s.node} receives every event written on any node", ok,
                 f"{s.label}: {first_mismatch(act, [(g.get('event_id'), g.get('type')) for g in lst])}")
        if ok:
            bad = [i for i, (a, b) in enumerate(zip(lst, gotD)) if a != b]
            ev.check("B46", f"node{s.node} sees frames identical to node0's", not bad,
                     f"frame #{bad[0] + 1 if bad else 0} differs: {diff(lst[bad[0]], gotD[bad[0]], 'node' + str(s.node), 'node0') if bad else ''}")
    for s in T:
        s.close()

    # B49 resume and replay: a fresh socket on another node replays (since, head] byte-identical to the live frames, then resumed.
    ev.at("B49")
    SR = ev.sock(1, O, "O@node1/replay")
    if not ev.need_ws([SR], ["B49"]):
        return
    SR.resume(D, 0)
    before, hit = SR.until(lambda g: g.get("type") in ("resumed", "error"), ev.wto + 1)
    rep_d = [g for g in before if g.get("channel_id") == D and "event_id" in g]
    ok = [(g.get("event_id"), g.get("type")) for g in rep_d] == act
    ev.check("B49", "resume since 0 on another node replays every event in order", ok,
             first_mismatch(act, [(g.get("event_id"), g.get("type")) for g in rep_d]))
    if ok:
        gone = {g.get("message_id") for g in gotD if g.get("type") == "message.deleted"}
        bad = [i for i, (a, b) in enumerate(zip(rep_d, gotD)) if a != b and a != s3_blank(b, gone)]
        ev.check("B49", "replayed frames equal the live frames as committed (a later edit does not change them)", not bad,
                 f"frame #{bad[0] + 1 if bad else 0}: {diff(rep_d[bad[0]], gotD[bad[0]], 'replay', 'live') if bad else ''}")
    ev.ack("B49", "replay ends with resumed{channel_id, head_event_id}", SR, hit, "resumed", D, lastD)
    m = ev.post("B49", O, D, "live after replay", node=0)
    ev.frame_is("B49", "after resumed, live events continue at head+1", SR, SR.next(ev.wto), "message.created", D, lastD + 1, m.get("id"))
    SR.close()


def phase_resume(ev, fx):
    O, slug = fx["O"], fx["slug"]
    Rc = create_channel(O.tok, slug, "evresume")["id"]
    ev.at("B49")
    SA = ev.sock(0, O, "O@node0/resume-a")
    if not ev.need_ws([SA], ["B49", "B50"]):
        return
    # B49 resume and replay: subscribe (H0) and close; 3 posts; a new socket on node2 resumes from H0 -> H0+1..H0+3, then resumed.
    H0 = ev.ack("B49", "subscribe -> subscribed head 0", SA, SA.subscribe(Rc), "subscribed", Rc, 0)
    H0 = H0 or 0
    SA.close()
    mids = [ev.post("B49", O, Rc, f"offline {n}", node=n).get("id") for n in range(3)]
    SB = ev.sock(2, O, "O@node2/resume-b")
    SB.resume(Rc, H0)
    before, hit = SB.until(lambda g: g.get("type") in ("resumed", "error"), ev.wto + 1)
    got = [(g.get("event_id"), g.get("type"), (g.get("message") or {}).get("id")) for g in before if "event_id" in g]
    want = [(H0 + i + 1, "message.created", mids[i]) for i in range(3)]
    ev.check("B49", "resume on a fresh socket (no subscribe) replays since+1..head in order", got == want, first_mismatch(want, got))
    ev.ack("B49", "replay ends with resumed head", SB, hit, "resumed", Rc, H0 + 3)
    # B50: since 0 is not older than the retained tail (earliest 1) -> no resume.gap
    gaps = [fsum(g) for g in before if g.get("type") == "resume.gap"]
    ev.check("B50", "resume since 0 (inside the retained tail) sends no resume.gap", not gaps, f"got {gaps[:1]} on {SB.label}")
    head = H0 + 3

    # B50 resume.gap: since+1 < earliest (any negative since) -> resume.gap{earliest_event_id}, retained tail, resumed, live.
    ev.at("B50")
    SG = ev.sock(1, O, "O@node1/gap")
    SG.resume(Rc, -1)
    f = SG.next(ev.wto)
    ev.check("B50", "resume since -1 -> first frame resume.gap{channel_id, earliest_event_id: 1}",
             isinstance(f, dict) and f.get("type") == "resume.gap" and f.get("channel_id") == Rc
             and isint(f.get("earliest_event_id")) and f.get("earliest_event_id") == 1,
             f"expected resume.gap ch{Rc} earliest 1 (int), got {fsum(f) if f else SG.err} on {SG.label}")
    before, hit = SG.until(lambda g: g.get("type") in ("resumed", "error"), ev.wto + 1)
    ids = [g.get("event_id") for g in before]
    ev.check("B50", "after resume.gap the retained events 1..head follow in order", ids == list(range(1, head + 1)),
             f"got event_ids {ids}, expected {list(range(1, head + 1))} on {SG.label}")
    ev.ack("B50", "then resumed with the head", SG, hit, "resumed", Rc, head)
    m = ev.post("B49", O, Rc, "live after resume", node=0)
    # B49: after resumed the socket is subscribed: live events continue at head+1
    ev.frame_is("B49", "after resumed, the next post arrives live as head+1", SB, SB.next(ev.wto), "message.created", Rc, head + 1, m.get("id"))
    ev.frame_is("B50", "after resume.gap + resumed, live events arrive (head+1)", SG, SG.next(ev.wto), "message.created", Rc, head + 1, m.get("id"))
    head += 1
    SG.resume(Rc, "x", expect_ok=False)
    f = ev.nxt(SG)
    ev.check("B50", "non-integer since_event_id -> error frame", isinstance(f, dict) and f.get("type") == "error",
             f"sent since_event_id 'x', got {fsum(f) if f else SG.err} on {SG.label}")
    SG.close()
    # B49: resume from head -> resumed first (no event frames); resume from beyond head -> resumed with the real head
    ev.at("B49")
    SB.resume(Rc, head)
    ev.ack("B49", "resume since head -> next frame is resumed (no events)", SB, SB.next(ev.wto), "resumed", Rc, head)
    SB.resume(Rc, head + 50)
    ev.ack("B49", "resume since beyond head -> resumed with the real head", SB, SB.next(ev.wto), "resumed", Rc, head)
    SB.close()
    # B49: writes racing a resume -> replayed + live ids contiguous, no duplicates, resumed head between them
    SW = ev.sock(1, O, "O@node1/race")
    statuses = []

    def writer():
        for i in range(5):
            statuses.append(call("POST", f"/api/channels/{Rc}/messages", {"body": f"race {i}"}, token=O.tok, node=(0, 2)[i % 2]).status)
            time.sleep(0.02)
    th = threading.Thread(target=writer, daemon=True)
    th.start()
    SW.resume(Rc, 2)
    th.join(15)
    target = head + 5
    seen, resumed_head, end = [], None, time.monotonic() + ev.wto + 1
    while time.monotonic() < end:
        g = SW.next(end - time.monotonic())
        if g is None:
            break
        if g.get("type") == "resumed":
            resumed_head = g.get("head_event_id")
            seen.append("R")
        elif isint(g.get("event_id")) and g.get("channel_id") == Rc:
            seen.append(g["event_id"])
            if g["event_id"] >= target:
                break
    ev.check("B49", "5 writes racing the resume: all posted", statuses == [201] * 5, f"POST statuses {statuses}")
    nums = [x for x in seen if x != "R"]
    ok = nums == list(range(3, target + 1)) and seen.count("R") == 1 and isint(resumed_head) and \
        all((x <= resumed_head) == (i < seen.index("R")) for i, x in enumerate(seen) if x != "R")
    ev.check("B49", "replay/live boundary under concurrent writes: contiguous, no duplicates, resumed between", ok,
             f"frames {seen} (R = resumed head {resumed_head}); expected 3..{target} once each on {SW.label}")
    SW.close()


def phase_dense(ev, fx):
    O, slug = fx["O"], fx["slug"]
    C1 = create_channel(O.tok, slug, "evdense-a")["id"]
    C2 = create_channel(O.tok, slug, "evdense-b")["id"]
    # B46 Dense per-channel event_id: posts in C1, C2, C1, C2, C1 -> C1 gets 1,2,3 and C2 gets 1,2 (not global, not message ids).
    ev.at("B46")
    SI = ev.sock(0, O, "O@node0/dense")
    if not ev.need_ws([SI], ["B46", "B45"]):
        return
    ev.ack("B45", "fresh channel -> head 0", SI, SI.subscribe(C1), "subscribed", C1, 0)
    ev.ack("B45", "fresh channel -> head 0", SI, SI.subscribe(C2), "subscribed", C2, 0)
    for ch, n in ((C1, 0), (C2, 1), (C1, 2), (C2, 0), (C1, 1)):
        ev.post("B46", O, ch, f"dense {n}", node=n)
    per, end = {C1: [], C2: []}, time.monotonic() + ev.wto + 1
    while sum(map(len, per.values())) < 5 and time.monotonic() < end:
        g = SI.next(end - time.monotonic())
        if g is None:
            break
        if g.get("channel_id") in per and isint(g.get("event_id")):
            per[g["channel_id"]].append(g["event_id"])
    ev.check("B46", "interleaved posts: each channel has its own 1,2,3 sequence",
             per[C1] == [1, 2, 3] and per[C2] == [1, 2], f"channel {C1} got {per[C1]} (want [1, 2, 3]), channel {C2} got {per[C2]} (want [1, 2])")
    # B45: the first event of a fresh channel is 1
    ev.check("B45", "first post in a fresh channel has event_id 1", per[C1][:1] == [1], f"channel {C1} first event_id {per[C1][:1]}")
    SI.close()
    # B46: the event is committed before the REST response: post on node0, then resume on node2 right away
    m = ev.post("B46", O, C1, "commit before response", node=0)
    SX = ev.sock(2, O, "O@node2/commit")
    SX.resume(C1, 3)
    f = SX.next(ev.wto)
    ev.frame_is("B46", "post on node0 then immediate resume on node2 -> the new event is there", SX, f, "message.created", C1, 4, m.get("id"))
    ev.ack("B46", "then resumed head 4", SX, SX.next(ev.wto), "resumed", C1, 4)
    SX.close()


def phase_load(ev, fx):
    O, slug = fx["O"], fx["slug"]
    K = create_channel(O.tok, slug, "evload")["id"]
    # B47 Density under concurrent writes: 6 threads x 50 posts (two per node) -> all 201, event_ids head+1..head+300 once,
    # each subscriber sees them in increasing order, and [(event_id, message.id)] is identical on the 3 nodes.
    ev.at("B47")
    subs = [ev.sock(n % 3, O, f"O@node{n % 3}/load{n // 3}") for n in range(int(os.environ.get("CHECK_LOAD_SUBS") or 3))]
    if not ev.need_ws(subs, ["B47", "B48"]):
        return
    heads = [ev.ack("B47", "subscriber subscribed before the writes", s, s.subscribe(K), "subscribed", K) for s in subs]
    hk = heads[0] if isint(heads[0]) else 0
    N, PER = 6, int(os.environ.get("CHECK_LOAD_PER") or 50)
    res = [[] for _ in range(N)]
    bar = threading.Barrier(N)
    stop_at = time.monotonic() + max(3.0, min(12.0, ev.rep.remaining() - 8))

    def writer(n):
        try:
            bar.wait(5)
        except threading.BrokenBarrierError:
            pass
        for i in range(PER):
            if time.monotonic() > stop_at:
                break
            t0 = time.monotonic()
            r = call("POST", f"/api/channels/{K}/messages", {"body": f"load n{n} #{i}"}, token=O.tok, node=n % 3, timeout=5)
            res[n].append((t0, r.status, r.get("message", "id"), r.text[:60], r.where))
            if r.status == 0:
                break
    ths = [threading.Thread(target=writer, args=(n,), daemon=True) for n in range(N)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(max(0.5, stop_at - time.monotonic() + 6))
    posts = [x for lst in res for x in lst]
    bad = [x for x in posts if x[1] != 201]
    ev.check("B47", f"{N * PER} concurrent posts ({N} writers, {N // 3} per node) all return 201", not bad and len(posts) == N * PER,
             f"{len(bad)} of {len(posts)} sent failed, e.g. {bad[0][1]} {bad[0][3]!r} ({bad[0][4]})" if bad else f"only {len(posts)} of {N * PER} posts sent in time")
    tpost = {x[2]: x[0] for x in posts if x[1] == 201 and isint(x[2])}
    n_ok = len(tpost)
    want = list(range(hk + 1, hk + 1 + n_ok))
    end = time.monotonic() + max(2.0, min(10.0, ev.rep.remaining() - 3))
    lists = []
    for s in subs:
        got = []
        s_end = max(end, time.monotonic() + 0.5)   # frames already queued are always read, even after a slow socket
        while len(got) < n_ok and time.monotonic() < s_end:
            g = s.next(min(1.5, s_end - time.monotonic()))   # 1.5 s without a frame: the rest is missing
            if g is None:
                break
            if g.get("channel_id") == K and g.get("type") == "message.created":
                got.append((g.get("event_id"), (g.get("message") or {}).get("id"), s.t))
        lists.append(got)
        eids = [x[0] for x in got]
        ev.check("B47", f"subscriber {s.label}: event_ids exactly head+1..head+{n_ok}, strictly increasing", eids == want,
                 f"{s.label}: {ids_summary(eids, want)} (head {hk}, channel {K})")
        ev.check("B47", f"subscriber {s.label}: frames are exactly the posted messages", {x[1] for x in got} == set(tpost),
                 f"{s.label}: {len({x[1] for x in got} & set(tpost))} of {n_ok} posted message ids seen")
        # B48 latency under the B47 load: median <= 300 ms, p95 <= 800 ms, no more than 1% missing
        lat = sorted(x[2] - tpost[x[1]] for x in got if x[1] in tpost)
        missing = n_ok - len(lat)
        if lat:
            med, p95 = statistics.median(lat), lat[max(0, -(-len(lat) * 95 // 100) - 1)]
            ev.check("B48", f"node{s.node} latency median <= 300ms and p95 <= 800ms", med <= 0.3 and p95 <= 0.8,
                     f"{s.label}: median {med * 1000:.0f}ms, p95 {p95 * 1000:.0f}ms over {len(lat)} frames")
        ev.check("B48", f"node{s.node} misses at most 1% of the expected frames", missing <= 0.01 * n_ok,
                 f"{s.label}: {missing} of {n_ok} message.created frames missing after waiting")
    pairs = [[(x[0], x[1]) for x in got] for got in lists]
    odd = next((k for k in range(1, len(pairs)) if pairs[k] != pairs[0]), None)
    ev.check("B47", "[(event_id, message.id)] identical on every subscriber (nodes 0, 1, 2)", odd is None,
             f"{subs[0].label} vs {subs[odd].label}: {first_mismatch(pairs[0], pairs[odd])}" if odd is not None else "")
    for s in subs:
        s.close()
    # B50: at least the last 1000 events are retained: resume since 0 after > 100 events -> no resume.gap, full replay
    if ev.rep.selected("B50"):
        ev.at("B50")
        n_ev = hk + n_ok
        SL = ev.sock(2, O, "O@node2/retain")
        if n_ev <= 100:
            ev.check("B50", "retention test needs > 100 events", False, f"not tested: only {n_ev} events in channel {K} (see B47)")
        elif ev.need_ws([SL], ["B50"]):
            SL.resume(K, 0)
            before, hit = SL.until(lambda g: g.get("type") in ("resumed", "error"), ev.wto + 2)
            gaps = [fsum(g) for g in before if g.get("type") == "resume.gap"]
            ids = [g.get("event_id") for g in before if g.get("type") != "resume.gap"]
            ev.check("B50", f"resume since 0 after {n_ev} events -> no resume.gap (>= 1000 events retained)", not gaps,
                     f"got {gaps[:1]} on {SL.label} (channel {K})")
            ev.check("B50", f"resume since 0 after {n_ev} events replays 1..{n_ev}", ids == list(range(1, n_ev + 1)),
                     f"{SL.label}: {ids_summary(ids, list(range(1, n_ev + 1)))} (channel {K})")
            ev.ack("B50", "then resumed with the head", SL, hit, "resumed", K, n_ev)
        SL.close()


# ---------------------------------------------------------------- entry points

PHASES = (
    ("handshake", phase_handshake, ["M0-3"]),
    ("live", phase_live, ["B37", "B38", "B39", "B40", "B41", "B48"]),
    ("script", phase_script, ["B41", "B42", "B43", "B44", "B45", "B46", "B48", "B49"]),
    ("resume", phase_resume, ["B49", "B50", "B41"]),
    ("dense", phase_dense, ["B46", "B45"]),
    ("load", phase_load, ["B47", "B48", "B50"]),
)
WS_RULES = [r for r in EVENT_RULES if r != "M0-3"]


def run_events(rep, ctx=None):
    """Run every selected rule of EVENT_RULES against the running cluster, reporting into rep."""
    ctx = ctx if isinstance(ctx, dict) else {}
    ev = Ev(rep)
    sel = [r for r in EVENT_RULES if rep.selected(r)]
    if not sel:
        return
    try:
        import websockets.sync.client  # noqa: F401
        has_ws = True
    except Exception:  # noqa: BLE001
        has_ws = False
    fx, skipped = {}, set()
    try:
        try:
            if any(r in sel for r in WS_RULES):
                ev.at(next(r for r in sel if r in WS_RULES))
                o = ctx.get("owner")
                fx["O"] = Who(*o) if o else Who(*register("evo"))
                fx["U"] = Who(*register("evu"))
                fx["V"] = Who(*register("evv"))
                ws, gen = create_workspace(fx["O"].tok, "ev")
                fx["slug"], fx["GEN"] = ws.get("slug"), gen.get("id")
        except CheckError as e:
            for r in sel:
                if r in WS_RULES:
                    ev.check(r, "setup (users, workspace)", False, f"not tested: {e}")
            sel = [r for r in sel if r not in WS_RULES]
        for name, fn, rids in PHASES:
            mine = [r for r in rids if r in sel]
            if not mine:
                continue
            if not has_ws and name != "handshake":
                for r in mine:
                    if r not in skipped:
                        skipped.add(r)
                        rep.skip(r, EVENT_RULES[r], "websockets 13.1 not importable; run with /opt/test-venv/bin/python")
                continue
            ev.cur = mine[0]
            try:
                fn(ev, fx)
            except Exception as e:  # noqa: BLE001  (CheckError = a setup request failed; anything else = check bug)
                if isinstance(e, CheckError):
                    msg = str(e)
                else:
                    import traceback
                    tb = traceback.extract_tb(e.__traceback__)
                    where = f"{os.path.basename(tb[-1].filename)}:{tb[-1].lineno}" if tb else "?"
                    msg = f"check crashed: {type(e).__name__}: {e} ({where})"
                cur = ev.cur if ev.cur in mine else mine[0]
                ev.check(cur, f"phase {name} stopped", False, msg)
                for r in mine:
                    if r != cur and r not in rep.status:
                        ev.check(r, f"phase {name} stopped", False, f"not tested: {msg[:120]}")
            finally:
                ev.close_all()
        # B38 / B41 audit summary: every frame of every phase went through Ev.audit
        if "B38" in sel and has_ws:
            ev.check("B38", f"all {ev.frames} frames were text frames holding one JSON object with a str type", ev.frames > 0,
                     "not tested: no WebSocket frame was received in any phase (see B37/B39)")
        if "B41" in sel and has_ws:
            ev.check("B41", f"all {ev.durables} durable frames had type/event_id/channel_id and the kind's payload", ev.durables > 0,
                     "not tested: no durable frame was received in any phase (see B39)")
        if ev.hidden:
            more = ", ".join(f"{r} +{n}" for r, n in ev.hidden.items())
            print(f"HINT events: more FAIL details hidden ({more}); rerun with -v to see all"[:200], flush=True)
    finally:
        ev.close_all()
    return ev


def main():
    rep = Reporter("events", rules=EVENT_RULES)
    ensure_cluster(rep)
    run_events(rep, {})
    rep.finish()


if __name__ == "__main__":
    main()

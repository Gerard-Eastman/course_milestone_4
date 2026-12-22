#!/usr/bin/env python3
"""Component D check: cluster robustness. D1-D5 killed HTTP node, D6-D11 Redis daemon + notifier + killed Redis,
D12-D13 performance under concurrent writes.

Run through the wrappers check_cluster_<k>.sh (common/run_checks.py); standalone:
    /opt/test-venv/bin/python check_cluster.py [-v] [--rules "D1-D5"]
Each block that kills something (a node in D1-D5, redis-server in D6-D11) kills ONLY the PID that owns the port
(lib.port_pids = ss -ltnp), never by name, and waits for the respawn before it ends, so the cluster is healthy
for the next check. D1-D5 kill node 0, 1, 2 in turn and stop at the first node with a FAIL. D6-D11 post once on every
node right after the Redis kill (connection refused), then hold :6379 for HOLD s (accept + close) so the outage outlasts
a fast respawn: posts on node 0 only must still reach nodes 1 and 2 within 1 s (database poll, not Redis).
A rule whose block stopped before testing it FAILs with "not tested"; finished rules are reported at once.
Fresh users/workspace/channels per run, so event_ids are exact. Written from instruction.md and cluster-*.md only.
env: CHECK_PERF_PER (50) posts per writer in D12/D13; CHECK_RESPAWN_WAIT (10) seconds allowed for a respawn.
"""
import json
import os
import queue
import signal
import socket
import statistics
import sys
import threading
import time

_D = os.path.dirname(os.path.abspath(__file__))  # common/ is ../common, or ../../common when packaged as /spec/<c>/checks
sys.path.insert(0, next((p for p in (os.path.join(_D, "..", "common"), os.path.join(_D, "..", "..", "common"))
                         if os.path.isfile(os.path.join(p, "lib.py"))), os.path.join(_D, "..", "common")))
from lib import *  # noqa: F401,F403,E402

DESC = {
    "D1": "a killed node takes nothing else down",
    "D2": "survivors serve reads and writes at once",
    "D3": "survivor sockets keep receiving, dense",
    "D4": "resume on another node after the kill",
    "D5": "killed node respawns, same id, old tokens",
    "D6": "redis-server on 6379, respawned",
    "D7": "PUBLISH huddle <node_id> after each write",
    "D8": "each node SUBSCRIBEs to huddle",
    "D9": "Redis down: writes on every node succeed",
    "D10": "Redis down: cross-node delivery, dense",
    "D11": "Redis back: nodes re-subscribe, publish",
    "D12": "concurrent writes on 3 nodes: 201, dense",
    "D13": "delivery latency median/p95/missing",
}
rep = Reporter("cluster", rules=DESC)
RESPAWN_WAIT = float(os.environ.get("CHECK_RESPAWN_WAIT") or 10)
RPORT = int(os.environ.get("REDIS_PORT") or 6379)
IRC_PORT = 6667
DATA = os.path.join(APP_DIR, "data")


class Fails:
    """Assertions of one rule: the FIRST failure is printed at once (so it survives a deadline); report() prints
    PASS at the end if nothing failed."""

    def __init__(self, rid):
        self.rid, self.errs, self.tested = rid, [], False

    def ok(self, cond, msg):
        self.tested = True
        if not cond:
            self.errs.append(msg)
            if len(self.errs) == 1:
                rep.fail(self.rid, DESC[self.rid], msg)
        return bool(cond)

    def report(self):
        if getattr(self, "done", False):
            return
        self.done = True
        if not self.tested:
            rep.fail(self.rid, DESC[self.rid], "not tested: an earlier step of this check failed (fix the first FAIL first)")
        elif not self.errs:
            rep.ok(self.rid, DESC[self.rid])


# ---------------------------------------------------------------- WebSocket subscriber with arrival times

class Sub:
    """One WS socket; a reader thread queues (arrival time, frame). Durable frames of interest are read with take()."""

    def __init__(self, node, tok, label):
        self.node, self.label, self.q, self.err, self.closed = node, label, queue.Queue(), "", False
        self.ws = ws_connect(node, tok, timeout=3)
        if self.ws is None:
            self.err = ws_error()
            return
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                m = self.ws.recv()
            except Exception:  # noqa: BLE001
                self.closed = True
                self.q.put((time.monotonic(), None))
                return
            try:
                f = json.loads(m)
            except ValueError:
                f = {"type": "<non-JSON>"}
            self.q.put((time.monotonic(), f))

    def send(self, obj):
        try:
            self.ws.send(json.dumps(obj))
            return True
        except Exception as e:  # noqa: BLE001
            self.err = f"send failed: {type(e).__name__}"
            return False

    def next(self, timeout):
        """(t, frame) or (None, None) on timeout/close. Skips frames without a channel_id (e.g. user.updated)."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None, None
            try:
                t, f = self.q.get(timeout=left)
            except queue.Empty:
                return None, None
            if f is None:
                self.q.put((t, None))   # stay closed
                return None, None
            if isinstance(f, dict) and f.get("channel_id") is None and f.get("type") not in ("error",):
                continue
            return t, f

    def control(self, typ, ch, timeout=2.0):
        """Wait for a control frame (subscribed/resumed) of channel ch; durable frames before it are returned too."""
        before, end = [], time.monotonic() + timeout
        while True:
            t, f = self.next(end - time.monotonic())
            if f is None:
                return before, None
            if f.get("type") == typ and f.get("channel_id") == ch:
                return before, f
            before.append((t, f))

    def subscribe(self, ch):
        """-> head_event_id (int) or None."""
        if self.ws is None or not self.send({"type": "subscribe", "channel_id": ch}):
            return None
        _, f = self.control("subscribed", ch)
        h = f.get("head_event_id") if f else None
        return h if type(h) is int else None

    def take(self, ch, n, timeout, kind="message.created"):
        """Up to n durable frames of kind in channel ch -> [(t, event_id, message id)]."""
        out, end = [], time.monotonic() + timeout
        while len(out) < n:
            t, f = self.next(end - time.monotonic())
            if f is None:
                break
            if f.get("channel_id") == ch and f.get("type") == kind:
                out.append((t, f.get("event_id"), (f.get("message") or {}).get("id")))
        return out

    def close(self):
        ws_close(self.ws)


def info(msg):
    """Timing notes for the spec authors (-v only; run_checks.py does not pass them on to the agent)."""
    if rep.verbose:
        print(f"INFO {msg}", flush=True)


def eids_text(got):
    return "[" + ", ".join(str(x[1]) for x in got[:8]) + ("...]" if len(got) > 8 else "]")


# ---------------------------------------------------------------- Redis over a raw socket (RESP)

def _resp_cmd(*parts):
    out = [f"*{len(parts)}\r\n".encode()]
    for p in parts:
        b = str(p).encode()
        out.append(b"$%d\r\n%s\r\n" % (len(b), b))
    return b"".join(out)


def _resp_read(f):
    line = f.readline()
    if not line:
        raise ConnectionError("redis closed the connection")
    t, rest = line[:1], line[1:].rstrip(b"\r\n")
    if t in (b"+", b"-"):
        return rest.decode("utf-8", "replace") if t == b"+" else Exception(rest.decode("utf-8", "replace"))
    if t == b":":
        return int(rest)
    if t == b"$":
        n = int(rest)
        if n < 0:
            return None
        data = f.read(n + 2)
        return data[:-2].decode("utf-8", "replace")
    if t == b"*":
        n = int(rest)
        return None if n < 0 else [_resp_read(f) for _ in range(n)]
    raise ConnectionError(f"bad RESP line {line[:40]!r}")


def redis(*parts, timeout=1.0):
    """One command on a fresh connection -> reply, or None if nothing answers on 127.0.0.1:RPORT."""
    try:
        s = socket.create_connection(("127.0.0.1", RPORT), timeout=timeout)
    except OSError:
        return None
    try:
        s.settimeout(timeout)
        s.sendall(_resp_cmd(*parts))
        return _resp_read(s.makefile("rb"))
    except (OSError, ConnectionError, ValueError):
        return None
    finally:
        s.close()


HOLD = 2.0   # seconds the check keeps :6379 busy after killing redis-server


class PortHog:
    """Listens on 127.0.0.1:port until `until` (monotonic), closing every connection at once (Redis 'down')."""

    def __init__(self, port, until):
        self.ok, self.err, self.until = False, "", until
        end = time.monotonic() + 0.3
        while True:    # the killed process's socket may take a moment to go away
            try:
                self.s = socket.socket()
                self.s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.s.bind(("127.0.0.1", port))
                self.s.listen(16)
                self.s.settimeout(0.05)
                self.ok = True
                break
            except OSError as e:
                self.s.close()
                self.err = f"bind failed: {e}"
                if time.monotonic() > end:
                    break
                time.sleep(0.01)
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        if not self.ok:
            return
        try:
            while time.monotonic() < self.until:
                try:
                    c, _ = self.s.accept()
                    c.close()
                except (TimeoutError, socket.timeout):
                    pass
                except OSError:
                    break
        finally:
            self.s.close()

    def join(self):
        self.t.join(max(0.0, self.until - time.monotonic()) + 1)


def numsub():
    r = redis("PUBSUB", "NUMSUB", "huddle")
    return r[1] if isinstance(r, list) and len(r) == 2 and type(r[1]) is int else None


class RedisSub:
    """External SUBSCRIBE huddle client; a thread queues (time, message data)."""

    def __init__(self):
        self.q, self.ok = queue.Queue(), False
        try:
            self.s = socket.create_connection(("127.0.0.1", RPORT), timeout=1)
            self.s.sendall(_resp_cmd("SUBSCRIBE", "huddle"))
            self.f = self.s.makefile("rb")
            self.s.settimeout(1)
            first = _resp_read(self.f)
            self.ok = isinstance(first, list) and first[:1] == ["subscribe"]
            self.s.settimeout(None)
        except (OSError, ConnectionError, ValueError):
            return
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            try:
                m = _resp_read(self.f)
            except Exception:  # noqa: BLE001
                return
            if isinstance(m, list) and len(m) == 3 and m[0] == "message":
                self.q.put((time.monotonic(), m[2]))

    def drain(self):
        while not self.q.empty():
            self.q.get_nowait()

    def wait(self, data, timeout):
        """True if a message with exactly this data arrives within timeout; also returns what else came."""
        end, other = time.monotonic() + timeout, []
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return False, other
            try:
                _, d = self.q.get(timeout=left)
            except queue.Empty:
                return False, other
            if d == data:
                return True, other
            other.append(d)

    def close(self):
        try:
            self.s.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- helpers

def post(tok, ch, body, node, timeout=3):
    t0 = time.monotonic()
    r = call("POST", f"/api/channels/{ch}/messages", {"body": body}, token=tok, node=node, timeout=timeout)
    return r, time.monotonic() - t0


def wait_health(node, total):
    """-> (Resp or None, seconds waited)."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < total:
        r = health(node, timeout=1)
        if r.status == 200:
            return r, time.monotonic() - t0
        time.sleep(0.2)
    return None, time.monotonic() - t0


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def sup_pid():
    try:
        with open(os.path.join(DATA, "supervisor.pid")) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def kill_port(port):
    """SIGKILL every PID that owns the port (ss -ltnp). -> list of PIDs killed."""
    pids = port_pids(port)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return pids


def settle(total=4.0):
    """Wait (bounded) until the 3 nodes answer health, so a slow respawn in an earlier block does not cascade."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < total and any(health(k, timeout=1).status != 200 for k in (0, 1, 2)):
        time.sleep(0.2)


def setup():
    settle()
    tok, user = register("dk")
    ws, _ = create_workspace(tok, "dk")
    return tok, user, ws["slug"]


# ================================================================ D.1: a killed HTTP node (D1-D5)

def victim_round(n, tok, user, slug, F):
    """Kill the owner of node n's port; test D1-D4 on the survivors and D5 on the respawned node.
    -> True if node n came back (the next victim may be tested)."""
    a, b = [k for k in (0, 1, 2) if k != n]
    C = create_channel(tok, slug, f"kill{n}")["id"]
    socks = {k: Sub(k, tok, f"node{k}") for k in (0, 1, 2)}
    extra = []
    try:
        for k, s in socks.items():
            if s.ws is None:
                F["D3"].ok(False, f"WS connect on node{k} failed before the kill: {s.err}")
                return True
            if s.subscribe(C) != 0:
                F["D3"].ok(False, f"subscribe on node{k} (fresh channel {C}) did not answer subscribed with head 0")
                return True
        r, _ = post(tok, C, "before the kill", n)
        if r.status != 201:
            F["D2"].ok(False, f"setup: post on node{n} before the kill: expected 201, got {r.status} {r.text[:60]}")
            return True
        m0 = r.get("message", "id")
        for k, s in socks.items():
            got = s.take(C, 1, 2.0)
            if [x[1] for x in got] != [1]:
                F["D3"].ok(False, f"setup: subscriber on node{k} did not get event 1 of channel {C} before the kill")
                return True
        before = {p: port_pids(p) for p in PORTS + [RPORT, IRC_PORT]}
        sp = sup_pid()
        victims = kill_port(PORTS[n])
        t_kill = time.monotonic()
        if not victims:
            F["D1"].ok(False, f"no PID owns :{PORTS[n]} (ss -ltnp); cannot kill node{n}")
            return False
        time.sleep(0.1)
        # D2: survivors answer at once
        for k in (a, b):
            h = health(k, timeout=2)
            F["D2"].ok(h.status == 200 and h.get("node_id") == k,
                       f"node{n} killed: GET /api/health on node{k}: expected 200 node_id {k}, got {h.status} {h.text[:50]}")
        lr = call("POST", "/api/auth/login", {"username": user["username"], "password": PASSWORD}, node=a, timeout=2)
        F["D2"].ok(lr.status == 200, f"node{n} killed: login on node{a}: expected 200, got {lr.status} {lr.text[:50]}")
        gr = call("GET", f"/api/channels/{C}/messages?limit=10", token=tok, node=b, timeout=2)
        ids = [x.get("id") for x in (gr.get("messages") or []) if isinstance(x, dict)]
        F["D2"].ok(gr.status == 200 and m0 in ids,
                   f"node{n} killed: GET messages on node{b}: expected 200 listing message {m0}, got {gr.status} ids {ids[:5]}")
        posted = []
        for k in (a, b):
            r, dt = post(tok, C, f"while node{n} is dead, via node{k}", k, timeout=2)
            if F["D2"].ok(r.status == 201, f"node{n} killed: POST message on node{k}: expected 201 within 2s, got "
                          f"{r.status} {r.text[:50]} after {dt:.1f}s"):
                posted.append(r.get("message", "id"))
        # D3: survivor sockets stay open and get both, dense
        F["D3"].ok(len(posted) == 2, f"node{n} killed: only {len(posted)} of 2 posts on node{a}/node{b} succeeded (see D2); "
                   "delivery not fully tested")
        for k in (a, b):
            got = socks[k].take(C, len(posted), 1.5)
            F["D3"].ok([x[1] for x in got] == [2, 3][:len(posted)] and [x[2] for x in got] == posted,
                       f"node{n} killed: subscriber on node{k} (channel {C}): expected events [2, 3] for messages "
                       f"{posted}, got {eids_text(got)}" + (" (socket closed)" if socks[k].closed else ""))
        # D1: nothing else went down (checked here and again at the end of the round, after the respawn)
        def same_owners(when):
            for p, old in before.items():
                if p == PORTS[n] or not old:
                    continue
                now = port_pids(p)
                F["D1"].ok(now == old, f"{when} kill -9 of node{n} (pid {victims}): :{p} owner changed {old} -> {now or 'none'} "
                           "(only the killed node may be restarted)")
            if sp is not None:
                F["D1"].ok(alive(sp), f"{when} kill -9 of node{n}: supervisor pid {sp} (/app/data/supervisor.pid) is not alive")
        same_owners("right after the")
        # D4: reconnect to a survivor and resume since the last event the victim's socket saw (1)
        rs = Sub(a, tok, f"resume@node{a}")
        extra.append(rs)
        F["D4"].ok(len(posted) == 2, f"node{n} killed: resume not fully tested: only {len(posted)} of 2 posts succeeded (see D2)")
        if F["D4"].ok(rs.ws is not None, f"node{n} killed: WS connect on node{a} failed: {rs.err}"):
            rs.send({"type": "resume", "channel_id": C, "since_event_id": 1})
            frames, done = rs.control("resumed", C, 2.0)
            ev = [(f.get("type"), f.get("event_id")) for _, f in frames if f.get("channel_id") == C]
            want = [("message.created", 2), ("message.created", 3)][:len(posted)]
            F["D4"].ok(ev == want and done is not None and done.get("head_event_id") == 1 + len(posted),
                       f"node{n} killed: resume since 1 on node{a}: expected {want} then resumed head {1 + len(posted)}, "
                       f"got {ev} then {'resumed head ' + str(done.get('head_event_id')) if done else 'no resumed frame'}")
            r, _ = post(tok, C, "live after resume", b, timeout=2)
            got = rs.take(C, 1, 1.5)
            F["D4"].ok(r.status == 201 and [x[1] for x in got] == [2 + len(posted)],
                       f"node{n} killed: after resume on node{a}, a post on node{b} must arrive live as event "
                       f"{2 + len(posted)}, got {eids_text(got)} (post {r.status})")
            if r.status == 201:
                posted.append(r.get("message", "id"))
                for k in (a, b):
                    socks[k].take(C, 1, 1.0)
        # D5: respawn
        back, waited = wait_health(n, max(0.5, RESPAWN_WAIT - (time.monotonic() - t_kill)))
        if back is None:
            F["D5"].ok(False, f"node{n} (:{PORTS[n]}) did not answer /api/health within {RESPAWN_WAIT:g}s after kill -9 "
                       "(supervisor.py must restart it)")
            return False
        info(f"node{n} answered /api/health {time.monotonic() - t_kill:.2f}s after kill -9")
        F["D5"].ok(back.get("node_id") == n, f"respawned :{PORTS[n]} reports node_id {back.get('node_id')!r}, expected {n}")
        now = port_pids(PORTS[n])
        F["D5"].ok(now and not set(now) & set(victims), f":{PORTS[n]} still owned by the killed pid {victims}")
        me = call("GET", "/api/auth/me", token=tok, node=n, timeout=2)
        F["D5"].ok(me.status == 200 and me.get("user", "id") == user["id"],
                   f"respawned node{n}: GET /api/auth/me with a token issued before the kill: expected 200, got {me.status}")
        head = 1 + len(posted)
        v = Sub(n, tok, f"respawned node{n}")
        extra.append(v)
        if not F["D5"].ok(v.ws is not None, f"respawned node{n}: WS connect failed: {v.err}"):
            return True
        h = v.subscribe(C)
        F["D5"].ok(h == head, f"respawned node{n}: subscribe channel {C}: expected head_event_id {head}, got {h!r}")
        r, _ = post(tok, C, "from the respawned node", n, timeout=2)
        F["D5"].ok(r.status == 201, f"respawned node{n}: POST message: expected 201, got {r.status} {r.text[:50]}")
        for s in (socks[a], socks[b], v):
            got = s.take(C, 1, 1.5)
            F["D5"].ok([x[1] for x in got] == [head + 1],
                       f"post on respawned node{n}: subscriber on {s.label} expected event {head + 1}, got {eids_text(got)}")
        r, _ = post(tok, C, "to the respawned node", a, timeout=2)
        got = v.take(C, 1, 1.5)
        F["D5"].ok([x[1] for x in got] == [head + 2],
                   f"post on node{a}: subscriber on respawned node{n} expected event {head + 2} within 1s, got {eids_text(got)}")
        same_owners(f"{time.monotonic() - t_kill:.1f}s after the")
        return True
    finally:
        for s in list(socks.values()) + extra:
            s.close()


def block_kill():
    ids = ["D1", "D2", "D3", "D4", "D5"]
    if not any(rep.want(r) for r in ids):
        return
    F = {r: Fails(r) for r in ids}
    try:
        tok, user, slug = setup()
        for n in (0, 1, 2):   # the first victim with a failure ends the block (its FAIL lines name the node)
            t0 = time.monotonic()
            back = victim_round(n, tok, user, slug, F)
            info(f"victim node{n}: round took {time.monotonic() - t0:.2f}s")
            if not back or any(F[r].errs for r in ids):
                break
    except CheckError as e:
        F["D2"].ok(False, str(e))
    for r in ids:
        F[r].report()


# ================================================================ D.2: Redis daemon, notifier, killed Redis (D6-D11)

def block_redis():
    ids = ["D6", "D7", "D8", "D9", "D10", "D11"]
    if not any(rep.want(r) for r in ids):
        return
    F = {r: Fails(r) for r in ids}
    socks, rsubs = [], []
    try:
        _redis_round(F, socks, rsubs)
    except CheckError as e:
        F["D9"].ok(False, str(e))
    finally:
        for s in socks + rsubs:
            s.close()
        if not port_pids(RPORT):   # leave the cluster as found: give the supervisor time to bring Redis back
            t0 = time.monotonic()
            while time.monotonic() - t0 < 5 and redis("PING") != "PONG":
                time.sleep(0.2)
    for r in ids:
        F[r].report()


def _wait_numsub(total):
    t0, n = time.monotonic(), None
    while time.monotonic() - t0 < total:
        n = numsub()
        if n is not None and n >= 3:
            return n, time.monotonic() - t0
        time.sleep(0.1)
    return n, time.monotonic() - t0


def _publish_round(F, rid, rs, tok, C, head, when):
    """Post once on each node; the external subscriber must see 'n' within 1 s. -> new head."""
    for n in (0, 1, 2):
        rs.drain()
        r, _ = post(tok, C, f"publish probe node{n}", n, timeout=2)
        if r.status != 201:
            F[rid].ok(False, f"{when}: POST message on node{n}: expected 201, got {r.status} {r.text[:50]}")
            continue
        head += 1
        hit, other = rs.wait(str(n), 1.0)
        F[rid].ok(hit, f"{when}: after a POST on node{n}, no PUBLISH huddle \"{n}\" within 1s"
                  + (f" (got {other[:3]})" if other else " (nothing published)")
                  + (" (a connection from before the kill is dead: an empty reply line = drop it and connect again)" if not hit and "respawn" in when else ""))
    return head


def _redis_round(F, socks, rsubs):
    # D6: Redis is up
    pong = redis("PING")
    if not F["D6"].ok(pong == "PONG", f"PING to 127.0.0.1:{RPORT}: expected PONG, got {pong!r} (supervisor.py must run redis-server)"):
        return
    for key, want in (("save", ""), ("appendonly", "no"), ("bind", "127.0.0.1")):
        got = redis("CONFIG", "GET", key)
        got = got[1] if isinstance(got, list) and len(got) == 2 else got
        F["D6"].ok(got == want, f"redis CONFIG GET {key}: expected {want!r}, got {got!r} "
                   "(start it with --port 6379 --bind 127.0.0.1 --save \"\" --appendonly no)")
    # D8: three subscribers on 'huddle'
    n, _ = _wait_numsub(3.0)
    F["D8"].ok(n is not None and n >= 3, f"PUBSUB NUMSUB huddle: expected >= 3 (one SUBSCRIBE per node), got {n!r}")
    tok, user, slug = setup()
    C = create_channel(tok, slug, "redis")["id"]
    # D7: a write on node n publishes 'n'
    rs = RedisSub()
    rsubs.append(rs)
    head = 0
    if F["D7"].ok(rs.ok, f"could not SUBSCRIBE huddle on 127.0.0.1:{RPORT} as a test client"):
        head = _publish_round(F, "D7", rs, tok, C, head, "Redis up")
    for k in (0, 1, 2):
        s = Sub(k, tok, f"node{k}")
        socks.append(s)
        if s.ws is None or s.subscribe(C) != head:
            F["D10"].ok(False, f"setup: WS subscribe on node{k} to channel {C} (head {head}) failed: {s.err}")
            return
    # kill redis-server (the port owner), then hold :6379 for HOLD s (accept + close at once) so the outage is long
    # enough to tell a database-poll fan-out from a Redis-only one; the supervisor's respawns fail meanwhile.
    old = kill_port(RPORT)
    t_kill = time.monotonic()
    if not F["D6"].ok(old, f"no PID owns :{RPORT} (ss -ltnp)"):
        return
    while time.monotonic() - t_kill < 0.3 and redis("PING", timeout=0.2) is not None:   # until the old process is gone
        time.sleep(0.005)
    sent = []          # (t_post, message id, node)

    def post_on(n, what):
        t0 = time.monotonic()
        r, dt = post(tok, C, f"redis down, via node{n}", n, timeout=2)
        if F["D9"].ok(r.status == 201, f"{t0 - t_kill:.2f}s after kill -9 of redis-server ({what}): POST message on "
                      f"node{n}: expected 201 within 2s, got {r.status} {r.text[:50]} after {dt:.1f}s"):
            sent.append((t0, r.get("message", "id"), n))
    # D9: at once, while nothing listens on :6379 (connection refused), one post on every node
    for n in (0, 1, 2):
        post_on(n, "nothing listening on 6379")
    hog = PortHog(RPORT, t_kill + HOLD)
    info(f"held :{RPORT} from {time.monotonic() - t_kill:.2f}s after the kill: {hog.ok} ({hog.err})")
    # D10: two posts on node0 only (nodes 1 and 2 have no local write to wake them), then node1 and node2
    for n, at in ((0, 0.3), (0, 0.4), (1, 1.6), (2, 1.7)):
        time.sleep(max(0.0, t_kill + at - time.monotonic()))
        post_on(n, "6379 held by the check")
    rr = call("GET", f"/api/channels/{C}/messages?limit=5", token=tok, node=2, timeout=2)
    F["D9"].ok(rr.status == 200, f"Redis down: GET messages on node2: expected 200, got {rr.status}")
    want = list(range(head + 1, head + 1 + len(sent)))
    if not F["D10"].ok(len(sent) == 7, f"Redis down: only {len(sent)} of 7 posts succeeded (see D9); delivery not fully tested"):
        if not sent:
            hog.join()
            return
    for s in socks:
        got = s.take(C, len(sent), 2.0)
        ok = [x[1] for x in got] == want and [x[2] for x in got] == [m for _, m, _ in sent]
        F["D10"].ok(ok, f"Redis down: subscriber on {s.label} expected events {want[0]}..{want[-1]} (posted on nodes "
                    f"{[x[2] for x in sent]}), got {eids_text(got)} within 2s" + (" (socket closed)" if s.closed else ""))
        if ok:
            lat = [g[0] - t for g, (t, _, _) in zip(got, sent)]
            worst = max(range(len(lat)), key=lambda i: lat[i])
            F["D10"].ok(lat[worst] <= 1.0, f"Redis down: subscriber on {s.label}: event {want[worst]} (posted on node"
                        f"{sent[worst][2]}) took {lat[worst] * 1000:.0f}ms (must be <= 1s: the 0.1s database poll delivers "
                        "without Redis)")
    head += len(sent)
    for r in ("D7", "D8", "D9", "D10"):   # finished: report now, so a slow respawn below cannot turn them into SKIP
        F[r].report()
    hog.join()
    t_rel = time.monotonic()
    # D6: respawn of redis-server once the port is free
    t_up = None
    while time.monotonic() - t_rel < 5.0:
        if redis("PING", timeout=0.5) == "PONG":
            t_up = time.monotonic()
            break
        time.sleep(0.1)
    if not F["D6"].ok(t_up is not None, f"redis-server not answering PING on :{RPORT} within 5s after kill -9 "
                      f"(+{HOLD:g}s with the port held by the check; supervisor.py must keep respawning it)"):
        return
    info(f"redis answered PING {t_up - t_rel:.2f}s after the check released :{RPORT} ({t_up - t_kill:.2f}s after kill -9)")
    now = port_pids(RPORT)
    F["D6"].ok(now and not set(now) & set(old), f":{RPORT} still owned by the killed pid {old}")
    # D11: re-subscribe within 3 s, publishes again, fan-out still dense
    n, waited = _wait_numsub(3.0)
    info(f"NUMSUB huddle = {n} {waited:.2f}s after Redis answered PING")
    F["D11"].ok(n is not None and n >= 3, f"3s after Redis came back: PUBSUB NUMSUB huddle = {n!r}, expected >= 3 "
                "(each node reconnects every 0.5s)")
    rs2 = RedisSub()
    rsubs.append(rs2)
    if F["D11"].ok(rs2.ok, "could not SUBSCRIBE huddle on the respawned Redis as a test client"):
        before = head
        head = _publish_round(F, "D11", rs2, tok, C, head, "Redis respawned")
        for s in socks:   # the publish round's frames: still dense after the outage
            got = s.take(C, head - before, 1.5)
            F["D11"].ok([x[1] for x in got] == list(range(before + 1, head + 1)),
                        f"Redis respawned: subscriber on {s.label} expected events {before + 1}..{head}, got {eids_text(got)}")


# ================================================================ D.3: performance (D12-D13)

def block_perf():
    ids = ["D12", "D13"]
    if not any(rep.want(r) for r in ids):
        return
    F = {r: Fails(r) for r in ids}
    subs = []
    try:
        _perf(F, subs)
    except CheckError as e:
        F["D12"].ok(False, str(e))
    finally:
        for s in subs:
            s.close()
    for r in ids:
        F[r].report()


def _perf(F, subs):
    tok, user, slug = setup()
    chans = [create_channel(tok, slug, f"perf{i}")["id"] for i in range(2)]
    for k in range(9):   # 3 sockets per node, each subscribed to both channels
        s = Sub(k % 3, tok, f"node{k % 3}/sock{k // 3}")
        subs.append(s)
        for C in chans:
            if s.ws is None or s.subscribe(C) != 0:
                F["D12"].ok(False, f"setup: WS subscribe on node{k % 3} to channel {C} failed: {s.err}")
                return
    N, PER = 6, int(os.environ.get("CHECK_PERF_PER") or 50)
    res = [[] for _ in range(N)]
    bar = threading.Barrier(N)
    stop_at = time.monotonic() + max(3.0, min(10.0, rep.remaining() - 8))

    def writer(w):
        try:
            bar.wait(5)
        except threading.BrokenBarrierError:
            pass
        for i in range(PER):
            if time.monotonic() > stop_at:
                break
            C = chans[(w + i) % 2]
            t0 = time.monotonic()
            r = call("POST", f"/api/channels/{C}/messages", {"body": f"perf w{w} #{i}"}, token=tok, node=w % 3, timeout=5)
            res[w].append((t0, C, r.status, r.get("message", "id"), r.text[:50], w % 3))
            if r.status == 0:
                break
    ths = [threading.Thread(target=writer, args=(w,), daemon=True) for w in range(N)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(max(0.5, stop_at - time.monotonic() + 6))
    posts = [x for lst in res for x in lst]
    bad = [x for x in posts if x[2] != 201]
    F["D12"].ok(not bad and len(posts) == N * PER,
                f"{len(bad)} of {len(posts)} concurrent posts failed, e.g. {bad[0][2]} {bad[0][4]!r} (node{bad[0][5]})" if bad
                else f"only {len(posts)} of {N * PER} concurrent posts were answered in time")
    sent = {x[3]: (x[0], x[1]) for x in posts if x[2] == 201 and type(x[3]) is int}
    per_ch = {C: sorted(m for m, (_, c) in sent.items() if c == C) for C in chans}
    total = len(sent)
    end = time.monotonic() + max(2.0, min(6.0, rep.remaining() - 2))
    worst = None
    for s in subs:
        got = {C: [] for C in chans}
        n = 0
        while n < total:
            t, f = s.next(max(0.0, min(1.5, end - time.monotonic())))
            if f is None:
                break
            C = f.get("channel_id")
            if f.get("type") == "message.created" and C in got:
                got[C].append((t, f.get("event_id"), (f.get("message") or {}).get("id")))
                n += 1
        lat = []
        for C in chans:
            eids = [x[1] for x in got[C]]
            want = list(range(1, len(per_ch[C]) + 1))
            F["D12"].ok(eids == want, f"subscriber {s.label}, channel {C}: expected event_ids 1..{len(want)} in order, "
                        f"got {len(eids)} frames" + ("" if eids == sorted(eids) else ", out of order")
                        + (f", first wrong at #{next(i for i, (x, y) in enumerate(zip(eids + [None] * len(want), want)) if x != y) + 1}"
                           if eids != want and len(eids) <= len(want) else ""))
            lat += [t - sent[m][0] for t, _, m in got[C] if m in sent]
        missing = total - len(lat)
        F["D13"].ok(missing <= 0.01 * total, f"subscriber {s.label}: {missing} of {total} message.created frames missing "
                    "(at most 1% allowed)")
        if lat:
            lat.sort()
            med, p95 = statistics.median(lat), lat[max(0, -(-len(lat) * 95 // 100) - 1)]
            F["D13"].ok(med <= 0.3 and p95 <= 0.8, f"subscriber {s.label}: median {med * 1000:.0f}ms, p95 {p95 * 1000:.0f}ms "
                        f"over {len(lat)} frames (limits: median <= 300ms, p95 <= 800ms)")
            if worst is None or p95 > worst[1]:
                worst = (med, p95, s.label)
    if worst:
        info(f"D13: {total} posts in {max(x[0] for x in posts) - min(x[0] for x in posts):.2f}s; worst subscriber "
             f"{worst[2]}: median {worst[0] * 1000:.0f}ms, p95 {worst[1] * 1000:.0f}ms")


def main():
    block_kill()
    block_redis()
    block_perf()
    rep.finish()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Contract probes used by the harness (verification-in-the-loop).

Stand-alone client-side tests of the running cluster. Every assertion is a value that
instruction.md states literally (status codes, envelope keys, numerics, selectors). The script
holds no application code. It is started by the harness (never by the agent) as a subprocess:

    python probes.py --tier fast|audit|gate --out result.json [--only id,id] [--deadline 40]

Tiers: fast = short non-destructive core set; audit = every non-destructive probe;
gate = audit + the two destructive resilience probes (SIGKILL of node 1 and of redis-server).
Result JSON: {"tier", "elapsed", "results": [{"id", "area", "status", "msg", "sec"}]} where
status is pass | fail | skip (blocked by a failed setup step, or out of time) | error (probe bug).
"""

import argparse
import http.client
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
from html.parser import HTMLParser
from urllib.parse import quote

HOST = "127.0.0.1"
PORTS = [8000, 8001, 8002]
PASSWORD = "probe-Pass-12345"
FAST, AUDIT, GATE = 1, 2, 3
DEADLINE = [time.time() + 3600]


class Fail(Exception):
    pass


class Blocked(Exception):
    pass


# ----------------------------------------------------------------------------- HTTP
class Resp:
    def __init__(self, status=0, body=b"", headers=None, err=""):
        self.status, self.body, self.headers, self.err = status, body, headers or {}, err
        try:
            self.json = json.loads(body.decode("utf-8")) if body else None
        except Exception:
            self.json = None

    def short(self):
        if not self.status:
            return f"no response ({self.err})"
        text = re.sub(r"\s+", " ", self.body.decode("utf-8", "replace"))[:60]
        return f"{self.status} {text}".strip()

    def get(self, key):
        return self.json.get(key) if isinstance(self.json, dict) else None


def call(method, path, body=None, token=None, node=0, timeout=5, raw=None, headers=None):
    hdrs = dict(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    timeout = max(0.5, min(timeout, DEADLINE[0] - time.time()))
    conn = http.client.HTTPConnection(HOST, PORTS[node], timeout=timeout)
    try:
        conn.request(method, path, body=data, headers=hdrs)
        r = conn.getresponse()
        return Resp(r.status, r.read(), {k.lower(): v for k, v in r.getheaders()})
    except socket.timeout:
        return Resp(err=f"timeout after {timeout:.0f} s on :{PORTS[node]}")
    except ConnectionRefusedError:
        return Resp(err=f"connection refused on :{PORTS[node]}")
    except Exception as e:  # noqa: BLE001
        return Resp(err=f"{type(e).__name__} on :{PORTS[node]}")
    finally:
        conn.close()


def want(r, status, what):
    ok = r.status in status if isinstance(status, tuple) else r.status == status
    if not ok:
        exp = "/".join(map(str, status)) if isinstance(status, tuple) else status
        raise Fail(f"{what}: expected {exp}, got {r.short()}")
    return r


def obj(r, key, what, keys=()):
    """Return the envelope member r.json[key]; fail if missing or lacking keys."""
    v = r.get(key)
    if v is None and not (isinstance(r.json, dict) and key in r.json):
        raise Fail(f"{what}: response has no '{key}' key, got {r.short()}")
    if keys:
        need(v, keys, f"{what} '{key}'")
    return v


def need(v, keys, what):
    if not isinstance(v, dict):
        raise Fail(f"{what}: expected an object, got {json.dumps(v)[:40]}")
    missing = [k for k in keys if k not in v]
    if missing:
        raise Fail(f"{what} lacks {', '.join(missing)}")


def check(cond, msg):
    if not cond:
        raise Fail(msg)


def sid(x):
    return str(x)


def rnd(n=3):
    return secrets.token_hex(n)


# ----------------------------------------------------------------------------- fixtures
class Ctx:
    """Lazily created shared fixtures. A failed setup step blocks (skips) the probes that need it."""

    def __init__(self):
        self.c = {}

    def _setup(self, r, status, what):
        if r.status != status:
            raise Blocked(f"setup step failed: {what} -> {r.short()}")
        return r

    def user(self, name):
        if ("u", name) not in self.c:
            username = f"vp{name}{rnd()}"
            r = self._setup(
                call("POST", "/api/auth/register", {"username": username, "password": PASSWORD, "display_name": f"Probe {name}"}),
                201,
                "POST /api/auth/register",
            )
            u, tok = r.get("user"), r.get("token")
            if not isinstance(u, dict) or "id" not in u or not tok:
                raise Blocked("setup step failed: register response lacks user.id or token")
            self.c[("u", name)] = {"id": u["id"], "username": username, "token": tok}
        return self.c[("u", name)]

    def ws(self):
        if "ws" not in self.c:
            a = self.user("a")
            slug = f"vp-{rnd()}"
            r = self._setup(call("POST", "/api/workspaces", {"slug": slug, "name": "Probe WS"}, a["token"]), 201, "POST /api/workspaces")
            w, g = r.get("workspace"), r.get("general_channel")
            if not isinstance(w, dict) or not isinstance(g, dict) or "id" not in g:
                raise Blocked("setup step failed: workspace create response lacks workspace or general_channel.id")
            self.c["ws"] = {"slug": slug, "id": w.get("id"), "general": g["id"]}
        return self.c["ws"]

    def member(self, name):
        """A user who is a plain member of the fixture workspace (joined #general on the open workspace)."""
        u = self.user(name)
        if ("m", name) not in self.c:
            w = self.ws()
            self._setup(call("POST", f"/api/channels/{w['general']}/join", {}, u["token"]), 200, "POST /api/channels/{general}/join")
            self.c[("m", name)] = True
        return u

    def channel(self, joiners=("b",), private=False, key=None):
        """A channel created by user a; `joiners` join it. Cached under `key` if given."""
        if key and ("ch", key) in self.c:
            return self.c[("ch", key)]
        a, w = self.user("a"), self.ws()
        body = {"name": f"ch-{rnd()}"}
        if private:
            body["is_private"] = True
        r = self._setup(call("POST", f"/api/workspaces/{w['slug']}/channels", body, a["token"]), 201, "POST /api/workspaces/{slug}/channels")
        ch = r.get("channel")
        if not isinstance(ch, dict) or "id" not in ch:
            raise Blocked("setup step failed: channel create response lacks channel.id")
        for j in joiners:
            u = self.member(j)
            self._setup(call("POST", f"/api/channels/{ch['id']}/join", {}, u["token"]), 200, "POST /api/channels/{id}/join")
        ch = {"id": ch["id"], "name": body["name"]}
        if key:
            self.c[("ch", key)] = ch
        return ch

    def post(self, ch_id, body="hello", who="a", node=0, **extra):
        u = self.user(who)
        r = self._setup(call("POST", f"/api/channels/{ch_id}/messages", {"body": body, **extra}, u["token"], node=node), 201, "POST /api/channels/{id}/messages")
        m = r.get("message")
        if not isinstance(m, dict) or "id" not in m:
            raise Blocked("setup step failed: message create response lacks message.id")
        return m


# ----------------------------------------------------------------------------- WebSocket / IRC helpers
def _ws_connect():
    try:
        from websockets.sync.client import connect

        return connect
    except Exception:  # noqa: BLE001
        return None


class WS:
    def __init__(self, node, token, timeout=3):
        connect = _ws_connect()
        if connect is None:
            raise Blocked("the harness has no websockets client here")
        self.url = f"ws://{HOST}:{PORTS[node]}/api/ws?token=<token>"
        self.c = connect(f"ws://{HOST}:{PORTS[node]}/api/ws?token={quote(str(token))}", open_timeout=timeout, close_timeout=1)
        self.seen, self.closed = [], False

    def send(self, o):
        self.c.send(json.dumps(o))

    def recv(self, timeout=3):
        try:
            m = self.c.recv(timeout=max(0.05, timeout))
        except TimeoutError:
            return None
        except Exception:  # noqa: BLE001
            self.closed = True
            return None
        try:
            f = json.loads(m)
        except Exception:  # noqa: BLE001
            f = {"_raw": str(m)[:60]}
        self.seen.append(f)
        return f

    def wait(self, pred, timeout=3):
        end = time.time() + timeout
        while time.time() < end and not self.closed:
            f = self.recv(end - time.time())
            if isinstance(f, dict) and pred(f):
                return f
        return None

    def close(self):
        try:
            self.c.close()
        except Exception:  # noqa: BLE001
            pass


def ws_open(node, token):
    try:
        return WS(node, token)
    except Blocked:
        raise
    except Exception as e:  # noqa: BLE001
        raise Fail(f"WebSocket ws://127.0.0.1:{PORTS[node]}/api/ws?token=<valid token>: connect failed ({type(e).__name__})") from None


def ws_subscribe(ws, ch_id):
    ws.send({"type": "subscribe", "channel_id": ch_id})
    f = ws.wait(lambda f: f.get("type") == "subscribed" and sid(f.get("channel_id")) == sid(ch_id), 3)
    if f is None:
        raise Fail('WS {"type":"subscribe","channel_id":id}: no {"type":"subscribed","channel_id","head_event_id"} frame within 3 s')
    check(isinstance(f.get("head_event_id"), int), "WS 'subscribed' frame: head_event_id must be an integer")
    return f["head_event_id"]


def ws_event(ws, kind, ch_id, timeout=3):
    return ws.wait(lambda f: f.get("type") == kind and sid(f.get("channel_id")) == sid(ch_id), timeout)


class IRC:
    def __init__(self, timeout=3):
        try:
            self.s = socket.create_connection((HOST, 6667), timeout=timeout)
        except Exception:  # noqa: BLE001  (reported once, by irc.listening)
            raise Blocked("nothing accepts connections on 127.0.0.1:6667") from None
        self.buf, self.lines = b"", []

    def send(self, line):
        try:
            self.s.sendall((line + "\r\n").encode())
        except Exception:  # noqa: BLE001
            pass

    def _pump(self, timeout):
        self.s.settimeout(max(0.05, timeout))
        try:
            data = self.s.recv(4096)
        except Exception:  # noqa: BLE001
            return False
        if not data:
            return False
        self.buf += data
        while b"\n" in self.buf:
            raw, self.buf = self.buf.split(b"\n", 1)
            line = raw.decode("utf-8", "replace").rstrip("\r")
            if line.startswith("PING"):
                self.send("PONG" + line[4:])
            self.lines.append(line)
        return True

    @staticmethod
    def cmd(line):
        parts = line.split(" ")
        return parts[1] if line.startswith(":") and len(parts) > 1 else parts[0]

    def until(self, pred, timeout=3, start=0):
        end = time.time() + timeout
        seen = start
        while True:
            for line in self.lines[seen:]:
                if pred(line):
                    return line
            seen = len(self.lines)
            if time.time() >= end or not self._pump(end - time.time()):
                for line in self.lines[seen:]:
                    if pred(line):
                        return line
                return None

    def numerics(self):
        return {self.cmd(line) for line in self.lines}

    def register(self, token, nick):
        self.send(f"PASS {token}")
        self.send(f"NICK {nick}")
        self.send(f"USER {nick} 0 * :{nick}")

    def close(self):
        try:
            self.s.close()
        except Exception:  # noqa: BLE001
            pass


def irc_session(ctx, who="a"):
    u = ctx.user(who)
    ctx.ws()
    irc = IRC()
    irc.register(u["token"], u["username"])
    if irc.until(lambda line: IRC.cmd(line) in ("422", "376", "005"), 4) is None:
        irc.close()
        raise Blocked("setup step failed: IRC registration (PASS/NICK/USER) got no 005/422 within 4 s")
    irc.until(lambda line: IRC.cmd(line) == "422", 0.5)
    return irc, u


def port_pids(port):
    try:
        out = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return set()
    pids = set()
    for line in out.splitlines():
        cols = line.split()
        if len(cols) >= 4 and cols[3].rsplit(":", 1)[-1] == str(port):
            pids.update(int(x) for x in re.findall(r"pid=(\d+)", line))
    return pids


# ----------------------------------------------------------------------------- registry
PROBES = []


def probe(pid, area, tier):
    def deco(fn):
        PROBES.append((pid, area, tier, fn))
        return fn

    return deco


# ----------------------------------------------------------------------------- Health / M0
@probe("health.nodes", "Health", FAST)
def p_health(ctx):
    bad = []
    for i, port in enumerate(PORTS):
        r = call("GET", "/api/health", node=i, timeout=3)
        if r.status != 200 or r.get("status") != "ok" or r.get("node_id") != i:
            bad.append(f":{port} -> {r.short()}")
    check(not bad, 'GET /api/health must return 200 {"status":"ok","node_id":0|1|2} on :8000/:8001/:8002; ' + "; ".join(bad))


@probe("ws.bad_token", "WebSocket", FAST)
def p_ws_bad_token(ctx):
    connect = _ws_connect()
    if connect is None:
        raise Blocked("the harness has no websockets client here")
    try:
        c = connect(f"ws://{HOST}:8000/api/ws?token=bogus-{rnd(8)}", open_timeout=3, close_timeout=1)
    except Exception:  # noqa: BLE001
        return
    end = time.time() + 2
    try:
        while time.time() < end:
            try:
                c.recv(timeout=end - time.time())
            except TimeoutError:
                break
            except Exception:  # noqa: BLE001
                return
        raise Fail("ws://127.0.0.1:8000/api/ws?token=<invalid>: the connection was accepted and stayed open; it must be rejected")
    finally:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


# ----------------------------------------------------------------------------- Auth / Profiles
@probe("auth.register", "Auth", FAST)
def p_register(ctx):
    name = f"vpr{rnd()}"
    r = want(call("POST", "/api/auth/register", {"username": name, "password": PASSWORD, "display_name": "Reg"}), 201, "POST /api/auth/register")
    u = obj(r, "user", "POST /api/auth/register", ("id", "username"))
    check(u["username"] == name, "POST /api/auth/register: user.username differs from the one sent")
    tok = r.get("token")
    check(isinstance(tok, str) and len(tok) >= 16, "POST /api/auth/register: 'token' must be a string of length >= 16")
    want(call("POST", "/api/auth/register", {"username": name, "password": PASSWORD}), 409, "POST /api/auth/register with a duplicate username")


@probe("auth.register_invalid", "Auth", FAST)
def p_register_invalid(ctx):
    want(call("POST", "/api/auth/register", {"username": f"bad name{rnd()}", "password": PASSWORD}), 400, "POST /api/auth/register with a space in username")
    want(call("POST", "/api/auth/register", {"username": f"vps{rnd()}", "password": "short7!"}), 400, "POST /api/auth/register with a 7-char password")


@probe("auth.login", "Auth", FAST)
def p_login(ctx):
    a = ctx.user("a")
    r = want(call("POST", "/api/auth/login", {"username": a["username"], "password": PASSWORD}), 200, "POST /api/auth/login")
    obj(r, "user", "POST /api/auth/login", ("id",))
    check(isinstance(r.get("token"), str) and len(r.get("token")) >= 16, "POST /api/auth/login: 'token' must be a string of length >= 16")
    want(call("POST", "/api/auth/login", {"username": a["username"], "password": PASSWORD + "x"}), 401, "POST /api/auth/login with a wrong password")


@probe("auth.me", "Auth", FAST)
def p_me(ctx):
    a = ctx.user("a")
    for node in (0, 1, 2):
        r = want(call("GET", "/api/auth/me", token=a["token"], node=node), 200, f"GET /api/auth/me on :{PORTS[node]} (token issued by :8000)")
        check(sid(obj(r, "user", "GET /api/auth/me", ("id",))["id"]) == sid(a["id"]), "GET /api/auth/me: user.id is not the token holder")
    want(call("GET", "/api/auth/me"), 401, "GET /api/auth/me without a token")
    want(call("GET", "/api/auth/me", token="invalid-" + rnd(8)), 401, "GET /api/auth/me with an invalid token")


@probe("users.get", "Profiles", AUDIT)
def p_user_get(ctx):
    a, b = ctx.user("a"), ctx.user("b")
    r = want(call("GET", f"/api/users/{b['id']}", token=a["token"]), 200, "GET /api/users/{id}")
    obj(r, "user", "GET /api/users/{id}", ("id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji"))
    want(call("GET", "/api/users/999999999", token=a["token"]), 404, "GET /api/users/{unknown id}")


@probe("users.patch_me", "Profiles", AUDIT)
def p_user_patch(ctx):
    u = ctx.user("p")
    want(call("PATCH", "/api/users/me", {"display_name": "Renamed P", "status_text": "busy", "timezone": "America/New_York"}, u["token"]), 200, "PATCH /api/users/me")
    r = want(call("GET", f"/api/users/{u['id']}", token=u["token"], node=1), 200, "GET /api/users/{id} on :8001")
    got = obj(r, "user", "GET /api/users/{id}")
    check(
        isinstance(got, dict) and got.get("display_name") == "Renamed P" and got.get("status_text") == "busy" and got.get("timezone") == "America/New_York",
        "PATCH /api/users/me {display_name,status_text,timezone} was not persisted (GET /api/users/{id} on :8001 shows old values)",
    )
    want(call("PATCH", "/api/users/me", {"timezone": "Not/A_Zone"}, u["token"]), 400, "PATCH /api/users/me with an invalid timezone")


# ----------------------------------------------------------------------------- Workspaces / roles
@probe("ws.create", "Workspaces", FAST)
def p_ws_create(ctx):
    a = ctx.user("a")
    slug = f"vq-{rnd()}"
    r = want(call("POST", "/api/workspaces", {"slug": slug, "name": "Probe"}, a["token"]), 201, "POST /api/workspaces")
    w = obj(r, "workspace", "POST /api/workspaces", ("id", "slug", "name", "owner_id", "join_mode"))
    check(w["join_mode"] == "open", f"POST /api/workspaces: workspace.join_mode must default to \"open\", got {json.dumps(w['join_mode'])}")
    check(sid(w["owner_id"]) == sid(a["id"]), "POST /api/workspaces: workspace.owner_id is not the creator")
    g = obj(r, "general_channel", "POST /api/workspaces", ("id", "name"))
    check(g["name"] == "general", "POST /api/workspaces: general_channel.name must be \"general\"")
    want(call("POST", "/api/workspaces", {"slug": slug, "name": "Dup"}, a["token"], node=1), 409, "POST /api/workspaces with a duplicate slug (on :8001)")


@probe("ws.list_detail", "Workspaces", AUDIT)
def p_ws_list(ctx):
    a, w, c = ctx.user("a"), ctx.ws(), ctx.user("c")
    r = want(call("GET", "/api/workspaces", token=a["token"]), 200, "GET /api/workspaces")
    lst = obj(r, "workspaces", "GET /api/workspaces")
    check(isinstance(lst, list) and any(isinstance(x, dict) and x.get("slug") == w["slug"] for x in lst), "GET /api/workspaces: the caller's own workspace is missing")
    r = want(call("GET", "/api/workspaces", token=c["token"]), 200, "GET /api/workspaces as a non-member")
    check(not any(isinstance(x, dict) and x.get("slug") == w["slug"] for x in (r.get("workspaces") or [])), "GET /api/workspaces lists a workspace the caller is not a member of")
    r = want(call("GET", f"/api/workspaces/{w['slug']}", token=a["token"]), 200, "GET /api/workspaces/{slug}")
    need(r.json, ("workspace", "channels", "read_state"), "GET /api/workspaces/{slug} response")
    check(any(isinstance(x, dict) and sid(x.get("id")) == sid(w["general"]) for x in (r.get("channels") or [])), "GET /api/workspaces/{slug}: 'channels' lacks #general")


@probe("ws.members", "Workspaces", AUDIT)
def p_ws_members(ctx):
    a, w = ctx.user("a"), ctx.ws()
    b = ctx.member("b")
    r = want(call("GET", f"/api/workspaces/{w['slug']}/members", token=a["token"]), 200, "GET /api/workspaces/{slug}/members")
    ms = obj(r, "members", "GET /api/workspaces/{slug}/members")
    roles = {sid(m.get("user_id")): m.get("role") for m in ms if isinstance(m, dict)} if isinstance(ms, list) else {}
    check(roles.get(sid(a["id"])) == "owner", "GET /api/workspaces/{slug}/members: creator must be listed as {user_id, role:\"owner\"}")
    check(roles.get(sid(b["id"])) == "member", "a user who joined #general of an open workspace must be listed in /members with role \"member\"")


@probe("ws.patch", "Workspaces", AUDIT)
def p_ws_patch(ctx):
    a, w = ctx.user("a"), ctx.ws()
    b = ctx.member("b")
    r = want(call("PATCH", f"/api/workspaces/{w['slug']}", {"name": "Probe WS 2"}, a["token"]), 200, "PATCH /api/workspaces/{slug} by the owner")
    check(obj(r, "workspace", "PATCH /api/workspaces/{slug}", ("name",))["name"] == "Probe WS 2", "PATCH /api/workspaces/{slug}: workspace.name not updated")
    want(call("PATCH", f"/api/workspaces/{w['slug']}", {"name": "nope"}, b["token"]), 403, "PATCH /api/workspaces/{slug} by a plain member")


@probe("roles.patch", "Roles", AUDIT)
def p_roles(ctx):
    a, w = ctx.user("a"), ctx.ws()
    e = ctx.member("e")
    base = f"/api/workspaces/{w['slug']}/members"
    r = want(call("PATCH", f"{base}/{e['id']}", {"role": "admin"}, a["token"]), 200, "PATCH /api/workspaces/{slug}/members/{user_id} {role:admin} by the owner")
    m = obj(r, "member", "PATCH .../members/{user_id}", ("user_id", "role"))
    check(m["role"] == "admin", "PATCH .../members/{user_id}: member.role must be \"admin\"")
    want(call("PATCH", f"{base}/{e['id']}", {"role": "owner"}, a["token"]), 400, "PATCH .../members/{user_id} {role:owner}")
    want(call("PATCH", f"{base}/{a['id']}", {"role": "member"}, e["token"]), 403, "PATCH .../members/{owner id} by an admin")
    b = ctx.member("b")
    want(call("POST", f"/api/workspaces/{w['slug']}/transfer_ownership", {"new_owner_id": b["id"]}, a["token"]), 400, "POST .../transfer_ownership to a non-admin")


@probe("roles.member_guest", "Roles", AUDIT)
def p_guest(ctx):
    a, w = ctx.user("a"), ctx.ws()
    b, g = ctx.member("b"), ctx.member("g")
    ch = ctx.channel(joiners=(), key="plain")
    path = f"/api/workspaces/{w['slug']}/channels"
    want(call("POST", path, {"name": f"priv-{rnd()}", "is_private": True}, b["token"]), 403, "POST .../channels {is_private:true} by a plain member")
    want(call("POST", path, {"name": f"pub-{rnd()}"}, b["token"]), 201, "POST .../channels (public) by a plain member")
    want(call("PATCH", f"/api/workspaces/{w['slug']}/members/{g['id']}", {"role": "guest"}, a["token"]), 200, "PATCH .../members/{user_id} {role:guest}")
    want(call("POST", path, {"name": f"gst-{rnd()}"}, g["token"]), 403, "POST .../channels by a guest")
    want(call("POST", f"/api/channels/{ch['id']}/join", {}, g["token"]), 403, "POST /api/channels/{id}/join (public channel) by a guest")


@probe("ws.invite_only", "Invitations", AUDIT)
def p_invite_only(ctx):
    a, c = ctx.user("a"), ctx.user("c")
    slug = f"vi-{rnd()}"
    r = want(call("POST", "/api/workspaces", {"slug": slug, "name": "Inv"}, a["token"]), 201, "POST /api/workspaces")
    gid = obj(r, "general_channel", "POST /api/workspaces", ("id",))["id"]
    r = want(call("PATCH", f"/api/workspaces/{slug}", {"join_mode": "invite_only"}, a["token"]), 200, "PATCH /api/workspaces/{slug} {join_mode:invite_only}")
    check(obj(r, "workspace", "PATCH /api/workspaces/{slug}", ("join_mode",))["join_mode"] == "invite_only", "PATCH /api/workspaces/{slug}: join_mode not updated")
    want(call("POST", f"/api/channels/{gid}/join", {}, c["token"]), 403, "POST /api/channels/{id}/join by a non-member of an invite_only workspace")
    r = want(call("POST", f"/api/workspaces/{slug}/invitations", {}, a["token"]), 201, "POST /api/workspaces/{slug}/invitations by the owner")
    code = obj(r, "invitation", "POST .../invitations", ("code",))["code"]
    r = call("POST", f"/api/invitations/{code}/accept", {}, c["token"])
    check(200 <= r.status < 300, f"POST /api/invitations/{{code}}/accept: expected success, got {r.short()}")
    want(call("POST", f"/api/channels/{gid}/join", {}, c["token"]), 200, "POST /api/channels/{id}/join after accepting the invitation")
    r = call("POST", f"/api/invitations/{code}/accept", {}, ctx.user("d")["token"])
    check(r.status == 404, f"accepting an exhausted invitation (max_uses defaults to 1): expected 404, got {r.short()}")


@probe("invitations.manage", "Invitations", AUDIT)
def p_invitations(ctx):
    a, w = ctx.user("a"), ctx.ws()
    b, c, d = ctx.member("b"), ctx.user("c"), ctx.user("d")
    base = f"/api/workspaces/{w['slug']}/invitations"
    want(call("POST", base, {}, b["token"]), 403, "POST .../invitations by a plain member")
    r = want(call("POST", base, {"invited_user_id": c["id"]}, a["token"]), 201, "POST .../invitations {invited_user_id}")
    code = obj(r, "invitation", "POST .../invitations", ("code",))["code"]
    r = want(call("GET", base, token=a["token"]), 200, "GET .../invitations by the owner")
    lst = obj(r, "invitations", "GET .../invitations")
    check(isinstance(lst, list) and any(isinstance(x, dict) and x.get("code") == code for x in lst), "GET .../invitations does not list the active invitation")
    want(call("POST", f"/api/invitations/{code}/accept", {}, d["token"]), 403, "accepting an invited_user_id-targeted invitation as a different user")
    want(call("POST", f"/api/invitations/nosuch{rnd(6)}/accept", {}, d["token"]), 404, "POST /api/invitations/{unknown code}/accept")
    r = want(call("DELETE", f"{base}/{code}", token=a["token"]), 200, "DELETE .../invitations/{code}")
    check(r.get("deleted") is True, 'DELETE .../invitations/{code} must return {"deleted":true}')
    want(call("POST", f"/api/invitations/{code}/accept", {}, c["token"]), 404, "accepting a revoked invitation")


@probe("groups.crud", "Groups", AUDIT)
def p_groups(ctx):
    a, w = ctx.user("a"), ctx.ws()
    b = ctx.member("b")
    base = f"/api/workspaces/{w['slug']}/groups"
    handle = f"team-{rnd()}"
    r = want(call("POST", base, {"handle": handle, "name": "Team", "user_ids": [b["id"]]}, a["token"]), 201, "POST /api/workspaces/{slug}/groups")
    g = r.get("group") if isinstance(r.get("group"), dict) else r.json
    need(g, ("id", "handle", "name", "member_user_ids"), "POST .../groups GroupObj")
    check([sid(x) for x in g["member_user_ids"]] == [sid(b["id"])], "POST .../groups: member_user_ids must equal the user_ids sent")
    r = want(call("GET", base, token=b["token"]), 200, "GET /api/workspaces/{slug}/groups")
    lst = obj(r, "groups", "GET .../groups")
    check(isinstance(lst, list) and any(isinstance(x, dict) and x.get("handle") == handle for x in lst), "GET .../groups does not list the new group")
    for i in (1, 2):
        r = want(call("DELETE", f"{base}/{handle}", token=a["token"]), 200, f"DELETE .../groups/{{handle}} (call {i}, must be idempotent)")
        check(r.get("deleted") is True, 'DELETE .../groups/{handle} must return {"deleted":true}')


# ----------------------------------------------------------------------------- Channels
@probe("ch.create", "Channels", FAST)
def p_ch_create(ctx):
    a, w = ctx.user("a"), ctx.ws()
    name = f"cc-{rnd()}"
    path = f"/api/workspaces/{w['slug']}/channels"
    r = want(call("POST", path, {"name": name}, a["token"]), 201, "POST /api/workspaces/{slug}/channels")
    ch = obj(r, "channel", "POST .../channels", ("id", "workspace_id", "name", "is_private", "is_dm", "topic", "is_archived"))
    check(ch["name"] == name and ch["is_private"] is False and ch["is_dm"] is False and ch["is_archived"] is False, "POST .../channels: expected name as sent, is_private/is_dm/is_archived false")
    check(ch["topic"] == "", f"POST .../channels: topic must default to \"\", got {json.dumps(ch['topic'])[:30]}")
    want(call("POST", path, {"name": name}, a["token"], node=2), 409, "POST .../channels with a duplicate name (on :8002)")


@probe("ch.join", "Channels", FAST)
def p_ch_join(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=(), key="plain")
    b = ctx.member("b")
    want(call("POST", f"/api/channels/{ch['id']}/join", {}, b["token"], node=1), 200, "POST /api/channels/{id}/join")
    want(call("POST", "/api/channels/999999999/join", {}, b["token"]), 404, "POST /api/channels/{unknown id}/join")
    r = want(call("GET", f"/api/channels/{ch['id']}/members", token=a["token"]), 200, "GET /api/channels/{id}/members")
    ms = obj(r, "members", "GET /api/channels/{id}/members")
    ids = {sid(m.get("id")) for m in ms if isinstance(m, dict)} if isinstance(ms, list) else set()
    check({sid(a["id"]), sid(b["id"])} <= ids, "GET /api/channels/{id}/members must list UserObj {id,...} for the creator and the joiner")


@probe("ch.private", "Channels", AUDIT)
def p_ch_private(ctx):
    a, w = ctx.user("a"), ctx.ws()
    b = ctx.member("b")
    p = ctx.channel(joiners=(), private=True)
    want(call("POST", f"/api/channels/{p['id']}/join", {}, b["token"]), 403, "POST /api/channels/{id}/join on a private channel without invite")
    r = want(call("GET", f"/api/workspaces/{w['slug']}", token=b["token"]), 200, "GET /api/workspaces/{slug}")
    check(not any(isinstance(x, dict) and sid(x.get("id")) == sid(p["id"]) for x in (r.get("channels") or [])), "GET /api/workspaces/{slug} shows a private channel to a non-member")
    want(call("GET", f"/api/channels/{p['id']}/pins", token=b["token"]), 403, "GET /api/channels/{id}/pins by a non-member of a private channel")


@probe("ch.topic_leave", "Channels", AUDIT)
def p_ch_topic(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",))
    b = ctx.user("b")
    r = want(call("PATCH", f"/api/channels/{ch['id']}", {"topic": "probe topic"}, a["token"]), 200, "PATCH /api/channels/{id} {topic}")
    check(obj(r, "channel", "PATCH /api/channels/{id}", ("topic",))["topic"] == "probe topic", "PATCH /api/channels/{id}: channel.topic not updated")
    want(call("PATCH", f"/api/channels/{ch['id']}", {"topic": "x" * 251}, a["token"]), 400, "PATCH /api/channels/{id} with a 251-char topic")
    for i in (1, 2):
        r = want(call("POST", f"/api/channels/{ch['id']}/leave", {}, b["token"]), 200, f"POST /api/channels/{{id}}/leave (call {i}, must be idempotent)")
        obj(r, "channel", "POST /api/channels/{id}/leave")


@probe("ch.archive", "Channels", AUDIT)
def p_ch_archive(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",))
    b = ctx.user("b")
    want(call("POST", f"/api/channels/{ch['id']}/archive", {}, b["token"]), 403, "POST /api/channels/{id}/archive by a non-owner")
    r = want(call("POST", f"/api/channels/{ch['id']}/archive", {}, a["token"]), 200, "POST /api/channels/{id}/archive by the workspace owner")
    check(obj(r, "channel", "POST .../archive", ("is_archived",))["is_archived"] is True, "POST .../archive: channel.is_archived must be true")
    want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "x"}, a["token"]), 423, "POST message to an archived channel")
    r = want(call("POST", f"/api/channels/{ch['id']}/unarchive", {}, a["token"]), 200, "POST /api/channels/{id}/unarchive")
    want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "x"}, a["token"]), 201, "POST message after unarchive")


@probe("pins", "Channels", AUDIT)
def p_pins(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    m = ctx.post(ch["id"], "pin me")
    for i in (1, 2):
        r = want(call("POST", f"/api/messages/{m['id']}/pin", {}, a["token"]), 200, f"POST /api/messages/{{id}}/pin (call {i}, idempotent)")
        obj(r, "pin", "POST /api/messages/{id}/pin", ("message_id", "pinned_by", "pinned_at"))
    r = want(call("GET", f"/api/channels/{ch['id']}/pins", token=a["token"]), 200, "GET /api/channels/{id}/pins")
    need(r.json, ("pins", "next_cursor"), "GET /api/channels/{id}/pins response")
    pins = r.get("pins")
    check(isinstance(pins, list) and len(pins) == 1, f"GET /api/channels/{{id}}/pins: expected exactly 1 pin after pinning one message twice, got {len(pins) if isinstance(pins, list) else pins}")
    need(pins[0], ("message", "pinned_by", "pinned_at"), "pins[0]")
    r = want(call("DELETE", f"/api/messages/{m['id']}/pin", token=a["token"]), 200, "DELETE /api/messages/{id}/pin")
    check(r.get("unpinned") is True, 'DELETE /api/messages/{id}/pin must return {"unpinned":true}')


# ----------------------------------------------------------------------------- Messages
MSG_KEYS = ("id", "channel_id", "author_id", "author", "body", "parent_id", "reply_count", "created_at", "edited_at", "files", "reactions", "mentions")


@probe("msg.post", "Messages", FAST)
def p_msg_post(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",), key="main")
    r = want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "first probe message"}, a["token"]), 201, "POST /api/channels/{id}/messages")
    m = obj(r, "message", "POST .../messages", MSG_KEYS)
    check(m["body"] == "first probe message" and sid(m["author_id"]) == sid(a["id"]) and sid(m["channel_id"]) == sid(ch["id"]), "POST .../messages: body/author_id/channel_id do not match the request")
    check(m["parent_id"] is None and m["reply_count"] == 0 and m["edited_at"] is None, "new top-level message must have parent_id null, reply_count 0, edited_at null")
    check(m["files"] == [] and m["reactions"] == [] and m["mentions"] == [], "new plain message must have files [], reactions [], mentions []")
    check(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:?\d\d)", str(m["created_at"])) is not None, f"message.created_at must be an RFC 3339 UTC string like 2026-05-16T08:07:34.123Z, got {str(m['created_at'])[:32]}")
    want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": ""}, a["token"]), 400, "POST .../messages with an empty body")
    want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "x"}), 401, "POST .../messages without a token")


@probe("msg.list", "Messages", FAST)
def p_msg_list(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    ids = [sid(ctx.post(ch["id"], f"m{i}")["id"]) for i in range(3)]
    r = want(call("GET", f"/api/channels/{ch['id']}/messages", token=a["token"], node=2), 200, "GET /api/channels/{id}/messages (on :8002)")
    need(r.json, ("messages", "next_cursor"), "GET .../messages response")
    got = [sid(m.get("id")) for m in r.get("messages") if isinstance(m, dict)] if isinstance(r.get("messages"), list) else []
    check(got == ids[::-1], "GET .../messages must return the channel's messages newest-first (3 posted on :8000, read on :8002)")
    check(r.get("next_cursor") is None, "GET .../messages: next_cursor must be null on the last page")


@probe("msg.pagination", "Messages", AUDIT)
def p_msg_page(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    ids = [sid(ctx.post(ch["id"], f"p{i}")["id"]) for i in range(3)]
    path = f"/api/channels/{ch['id']}/messages"
    r = want(call("GET", f"{path}?limit=2", token=a["token"]), 200, "GET .../messages?limit=2")
    page1 = [sid(m.get("id")) for m in (r.get("messages") or []) if isinstance(m, dict)]
    cur = r.get("next_cursor")
    check(page1 == ids[::-1][:2] and isinstance(cur, str) and cur, "GET .../messages?limit=2 with 3 messages: expected the 2 newest and a string next_cursor")
    r = want(call("GET", f"{path}?limit=2&cursor={quote(cur)}", token=a["token"], node=1), 200, "GET .../messages?limit=2&cursor=<next_cursor> on :8001")
    page2 = [sid(m.get("id")) for m in (r.get("messages") or []) if isinstance(m, dict)]
    check(page2 == ids[:1] and r.get("next_cursor") is None, "second page (cursor from :8000 used on :8001): expected the oldest message and next_cursor null")
    want(call("GET", f"{path}?limit=0", token=a["token"]), 400, "GET .../messages?limit=0")
    want(call("GET", f"{path}?limit=201", token=a["token"]), 400, "GET .../messages?limit=201")
    want(call("GET", f"{path}?cursor=not-a-cursor", token=a["token"]), 400, "GET .../messages?cursor=<malformed>")


@probe("msg.thread", "Messages", FAST)
def p_thread(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    parent = ctx.post(ch["id"], "parent")
    r1 = want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "r1", "parent_id": parent["id"]}, a["token"]), 201, "POST .../messages {parent_id}")
    check(sid(obj(r1, "message", "POST .../messages {parent_id}", ("parent_id",))["parent_id"]) == sid(parent["id"]), "reply: message.parent_id must be the parent id")
    ctx.post(ch["id"], "r2", parent_id=parent["id"])
    r = want(call("GET", f"/api/messages/{parent['id']}/replies", token=a["token"]), 200, "GET /api/messages/{parent_id}/replies")
    need(r.json, ("replies", "next_cursor"), "GET .../replies response")
    check([m.get("body") for m in r.get("replies") if isinstance(m, dict)] == ["r1", "r2"], "GET /api/messages/{parent_id}/replies must list the replies oldest-first")
    r = want(call("GET", f"/api/channels/{ch['id']}/messages", token=a["token"]), 200, "GET .../messages")
    top = [m for m in (r.get("messages") or []) if isinstance(m, dict) and sid(m.get("id")) == sid(parent["id"])]
    check(top and top[0].get("reply_count") == 2, "parent message must show reply_count 2 after two replies")


@probe("msg.edit_delete", "Messages", AUDIT)
def p_edit_delete(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",), key="main")
    b = ctx.user("b")
    m = ctx.post(ch["id"], "to edit")
    want(call("PATCH", f"/api/messages/{m['id']}", {"body": "hacked"}, b["token"]), 403, "PATCH /api/messages/{id} by a non-author")
    r = want(call("PATCH", f"/api/messages/{m['id']}", {"body": "edited"}, a["token"]), 200, "PATCH /api/messages/{id} by the author")
    e = obj(r, "message", "PATCH /api/messages/{id}", ("body", "edited_at"))
    check(e["body"] == "edited" and e["edited_at"], "PATCH /api/messages/{id}: body must change and edited_at must be set")
    mb = ctx.post(ch["id"], "b's message", who="b")
    c = ctx.member("f")
    want(call("DELETE", f"/api/messages/{mb['id']}", token=c["token"]), 403, "DELETE /api/messages/{id} by a user who is neither author nor owner")
    for i in (1, 2):
        r = want(call("DELETE", f"/api/messages/{m['id']}", token=a["token"]), 200, f"DELETE /api/messages/{{id}} (call {i}, idempotent)")
        check(r.get("deleted") is True, 'DELETE /api/messages/{id} must return {"deleted":true}')
    want(call("PATCH", f"/api/messages/{m['id']}", {"body": "again"}, a["token"]), 409, "PATCH a deleted message")


@probe("msg.reactions", "Messages", FAST)
def p_reactions(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",), key="main")
    b = ctx.user("b")
    m = ctx.post(ch["id"], "react to me")
    path = f"/api/messages/{m['id']}/reactions"

    def one(r, what):
        rs = obj(r, "reactions", what)
        hit = [x for x in rs if isinstance(x, dict) and x.get("emoji") == "👍"] if isinstance(rs, list) else []
        check(len(hit) == 1, f"{what}: 'reactions' must hold one {{emoji,count,user_ids}} entry for the emoji")
        need(hit[0], ("emoji", "count", "user_ids"), f"{what} reactions[0]")
        return hit[0]

    for i in (1, 2):
        x = one(want(call("POST", path, {"emoji": "👍"}, a["token"]), 200, f"POST /api/messages/{{id}}/reactions (call {i})"), "POST .../reactions")
        check(x["count"] == 1 and [sid(u) for u in x["user_ids"]] == [sid(a["id"])], "reaction must be idempotent per (user, emoji): count 1, user_ids [caller]")
    x = one(want(call("POST", path, {"emoji": "👍"}, b["token"], node=1), 200, "POST .../reactions by a second user"), "POST .../reactions")
    check(x["count"] == 2, "two users reacting with the same emoji: count must be 2")
    r = want(call("DELETE", f"{path}/{quote('👍')}", token=b["token"]), 200, "DELETE /api/messages/{id}/reactions/{emoji}")
    x = one(r, "DELETE .../reactions/{emoji}")
    check(x["count"] == 1, "after one user removes the reaction: count must be 1")


@probe("msg.mentions", "Mentions", AUDIT)
def p_mentions(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",), key="main")
    b = ctx.user("b")
    m = ctx.post(ch["id"], f"hi @{b['username']} and @{a['username']} and mail x@{b['username']}.com @{b['username']}")
    check([sid(x) for x in (m.get("mentions") or [])] == [sid(b["id"])], "message.mentions must be [id of the @mentioned member]: no self-mention, deduped, no in-word match")


@probe("slash", "Slash commands", AUDIT)
def p_slash(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    path = f"/api/channels/{ch['id']}/messages"
    r = want(call("POST", path, {"body": "/me waves"}, a["token"]), 201, "POST message \"/me waves\"")
    check(obj(r, "message", "/me", ("body",))["body"] == "/me waves", "\"/me waves\" must be stored with body kept literally as \"/me waves\"")
    r = want(call("POST", path, {"body": "/shrug oh well"}, a["token"]), 201, "POST message \"/shrug oh well\"")
    body = obj(r, "message", "/shrug", ("body",))["body"]
    check(body in ("oh well ¯\\_(ツ)_/¯", "oh well ¯\\\\_(ツ)_/¯"), f"\"/shrug oh well\" must store body \"oh well ¯\\_(ツ)_/¯\", got {json.dumps(body, ensure_ascii=False)[:40]}")
    want(call("POST", path, {"body": "/me"}, a["token"]), 400, "POST message \"/me\" without text")
    want(call("POST", path, {"body": "/nosuchcommand x"}, a["token"]), 400, "POST message with an unknown slash command")
    want(call("POST", path, {"body": "//literal text"}, a["token"]), 201, "POST message \"//literal text\"")
    r = want(call("POST", path, {"body": "/topic probe slash topic"}, a["token"]), 201, "POST message \"/topic ...\"")
    check(isinstance(r.json, dict) and "message" in r.json and r.json["message"] is None, "\"/topic ...\" must return 201 with message:null")
    check(isinstance(r.get("channel"), dict) and r.get("channel").get("topic") == "probe slash topic", "\"/topic ...\" must return the updated channel with the new topic")


@probe("read_state", "Read state", AUDIT)
def p_read(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    ctx.post(ch["id"], "one")
    ctx.post(ch["id"], "two")
    path = f"/api/channels/{ch['id']}/read"
    r = want(call("GET", path, token=a["token"]), 200, "GET /api/channels/{id}/read")
    obj(r, "read_state", "GET /api/channels/{id}/read", ("channel_id", "last_read_event_id", "unread_count", "mention_count"))
    r = want(call("POST", path, {"last_read_event_id": 1}, a["token"]), 200, "POST /api/channels/{id}/read {last_read_event_id:1}")
    rs = obj(r, "read_state", "POST /api/channels/{id}/read", ("last_read_event_id",))
    check(rs["last_read_event_id"] == 1, f"POST .../read {{last_read_event_id:1}} (channel has 2 messages): read_state.last_read_event_id must be 1, got {rs['last_read_event_id']}")
    r = want(call("POST", path, {"last_read_event_id": 0}, a["token"]), 200, "POST /api/channels/{id}/read {last_read_event_id:0}")
    check(obj(r, "read_state", "POST .../read", ("last_read_event_id",))["last_read_event_id"] == 1, "POST .../read must never move the cursor backwards (1 then 0 must stay 1)")


@probe("dms", "DMs", AUDIT)
def p_dms(ctx):
    a, b = ctx.user("a"), ctx.member("b")
    r1 = want(call("POST", "/api/dms", {"user_id": b["id"]}, a["token"]), 200, "POST /api/dms")
    cid = obj(r1, "channel_id", "POST /api/dms")
    r2 = want(call("POST", "/api/dms", {"user_id": a["id"]}, b["token"], node=1), 200, "POST /api/dms from the other user (on :8001)")
    r3 = want(call("POST", "/api/dms", {"user_id": b["id"]}, a["token"]), 200, "POST /api/dms repeated")
    check(cid is not None and r2.get("channel_id") == cid and r3.get("channel_id") == cid, "POST /api/dms must return the same channel_id in both directions and on repeated calls")


@probe("files", "Files", AUDIT)
def p_files(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    content = f"probe file {rnd(8)}\n".encode()
    bnd = "----probe" + rnd(8)
    raw = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; filename="probe.txt"\r\nContent-Type: text/plain\r\n\r\n').encode() + content + f"\r\n--{bnd}--\r\n".encode()
    r = want(call("POST", "/api/files", token=a["token"], raw=raw, headers={"Content-Type": f"multipart/form-data; boundary={bnd}"}), 201, "POST /api/files (multipart, part 'file')")
    f = obj(r, "file", "POST /api/files", ("id", "uploader_id", "filename", "content_type", "size", "created_at"))
    check(f["filename"] == "probe.txt" and f["size"] == len(content), "POST /api/files: file.filename/size do not match the upload")
    want(call("GET", f"/api/files/{f['id']}", token=a["token"]), 200, "GET /api/files/{id}")
    want(call("GET", "/api/files/999999999", token=a["token"]), 404, "GET /api/files/{unknown id}")
    r = want(call("GET", f"/api/files/{f['id']}/download", token=a["token"], node=2), 200, "GET /api/files/{id}/download (on :8002)")
    check(r.body == content, "GET /api/files/{id}/download must return the uploaded bytes")
    check(r.headers.get("content-type", "").startswith("text/plain") and "probe.txt" in r.headers.get("content-disposition", ""), "download must send the stored Content-Type and a Content-Disposition header with the filename")
    r = want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "with file", "file_ids": [f["id"]]}, a["token"]), 201, "POST message with file_ids")
    files = obj(r, "message", "POST message with file_ids", ("files",))["files"]
    check(isinstance(files, list) and len(files) == 1 and isinstance(files[0], dict) and sid(files[0].get("id")) == sid(f["id"]), "message.files must list the attached FileObj")
    want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "again", "file_ids": [f["id"]]}, a["token"]), 400, "attaching an already-attached file")


@probe("search", "Search", AUDIT)
def p_search(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    word = f"needle{rnd(5)}"
    ctx.post(ch["id"], f"find the {word} here")
    r = want(call("GET", f"/api/search?q={word}", token=a["token"], node=1), 200, "GET /api/search?q=<text> (on :8001)")
    need(r.json, ("results", "next_cursor"), "GET /api/search response")
    check(isinstance(r.get("results"), list) and word in json.dumps(r.get("results")), "GET /api/search?q=<text>: 'results' does not contain the matching message")
    c = ctx.user("c")
    r = want(call("GET", f"/api/search?q={word}", token=c["token"]), 200, "GET /api/search as a non-member")
    check(word not in json.dumps(r.get("results")), "GET /api/search must only match channels the caller can access")


# ----------------------------------------------------------------------------- WebSocket
@probe("ws.fanout", "WebSocket", FAST)
def p_ws_fanout(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",))
    b = ctx.user("b")
    ws = ws_open(2, b["token"])
    try:
        head = ws_subscribe(ws, ch["id"])
        ids = []
        for i, node in enumerate((1, 0), start=1):
            ctx.post(ch["id"], f"fan {i}", node=node)
            f = ws_event(ws, "message.created", ch["id"])
            check(f is not None, f"WS subscriber on :8002 got no {{\"type\":\"message.created\"}} frame within 3 s for a message posted on :{PORTS[node]}")
            ids.append(f.get("event_id"))
        check(isinstance(ids[0], int) and ids[0] > head and ids[1] == ids[0] + 1, f"message.created event_id must be dense per channel: two consecutive messages after head_event_id {head} got event_ids {ids}")
    finally:
        ws.close()


@probe("ws.event_kinds", "WebSocket", AUDIT)
def p_ws_kinds(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=("b",))
    b = ctx.user("b")
    ws = ws_open(1, b["token"])
    try:
        head = ws_subscribe(ws, ch["id"])
        m = ctx.post(ch["id"], "kinds")
        steps = [
            ("message.created", None),
            ("message.reply", lambda: call("POST", f"/api/channels/{ch['id']}/messages", {"body": "re", "parent_id": m["id"]}, a["token"])),
            ("message.updated", lambda: call("PATCH", f"/api/messages/{m['id']}", {"body": "kinds2"}, a["token"])),
            ("reaction.added", lambda: call("POST", f"/api/messages/{m['id']}/reactions", {"emoji": "👍"}, a["token"])),
            ("reaction.removed", lambda: call("DELETE", f"/api/messages/{m['id']}/reactions/{quote('👍')}", token=a["token"])),
            ("message.deleted", lambda: call("DELETE", f"/api/messages/{m['id']}", token=a["token"])),
        ]
        bad, prev = [], head
        for kind, act in steps:
            if act:
                r = act()
                if not 200 <= r.status < 300:
                    raise Blocked(f"setup step failed: request for {kind} -> {r.short()}")
            f = ws_event(ws, kind, ch["id"], 2)
            if f is None:
                bad.append(f"{kind}: no frame")
            elif not isinstance(f.get("event_id"), int) or f["event_id"] <= prev:
                bad.append(f"{kind}: event_id {f.get('event_id')} (must be above {prev})")
            else:
                prev = f["event_id"]
        check(not bad, "durable WS frames must use the pinned kinds with dense event_id; " + "; ".join(bad[:4]))
    finally:
        ws.close()


@probe("ws.resume", "WebSocket", AUDIT)
def p_ws_resume(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    ws = ws_open(0, a["token"])
    try:
        head = ws_subscribe(ws, ch["id"])
    finally:
        ws.close()
    for i in range(3):
        ctx.post(ch["id"], f"missed {i}", node=i)
    ws = ws_open(1, a["token"])
    try:
        ws.send({"type": "resume", "channel_id": ch["id"], "since_event_id": head})
        f = ws.wait(lambda f: f.get("type") == "resumed" and sid(f.get("channel_id")) == sid(ch["id"]), 3)
        check(f is not None, 'WS {"type":"resume","since_event_id":n} on another node: no {"type":"resumed"} frame within 3 s')
        got = [x.get("event_id") for x in ws.seen if isinstance(x, dict) and x.get("type") == "message.created"]
        ok = len(got) == 3 and all(isinstance(g, int) for g in got) and got[0] > head and got == [got[0], got[0] + 1, got[0] + 2] and f.get("head_event_id") == got[2]
        check(ok, f"resume must replay the 3 missed message.created events in order before 'resumed', whose head_event_id is the last one; got event_ids {got} and head_event_id {f.get('head_event_id')} after since_event_id {head}")
    finally:
        ws.close()


# ----------------------------------------------------------------------------- IRC
@probe("irc.register", "IRC gateway", AUDIT)
def p_irc_register(ctx):
    a = ctx.user("a")
    ctx.ws()
    irc = IRC()
    try:
        irc.register(a["token"], a["username"])
        irc.until(lambda line: IRC.cmd(line) == "422", 4)
        missing = [n for n in ("001", "002", "003", "004", "005", "422") if n not in irc.numerics()]
        check(not missing, "IRC registration (PASS <token>, NICK, USER) must emit 001-005 then 422; missing: " + " ".join(missing))
        irc.send("FROBNICATE x")
        check(irc.until(lambda line: IRC.cmd(line) == "421", 3) is not None, "IRC unknown command must be answered with 421 ERR_UNKNOWNCOMMAND")
    finally:
        irc.close()


@probe("irc.bad_pass", "IRC gateway", AUDIT)
def p_irc_bad_pass(ctx):
    irc = IRC()
    try:
        irc.register("wrong-" + rnd(8), f"vpx{rnd()}")
        check(irc.until(lambda line: IRC.cmd(line) == "464", 4) is not None, "IRC PASS with a bad token must be answered with 464")
    finally:
        irc.close()


@probe("irc.join", "IRC gateway", AUDIT)
def p_irc_join(ctx):
    irc, _ = irc_session(ctx)
    w = ctx.ws()
    try:
        n = len(irc.lines)
        irc.send(f"JOIN #{w['slug']}/general")
        irc.until(lambda line: IRC.cmd(line) == "366", 3, start=n)
        new = irc.lines[n:]
        check(any(IRC.cmd(x) == "JOIN" for x in new) and any(IRC.cmd(x) == "353" for x in new) and any(IRC.cmd(x) == "366" for x in new), "IRC JOIN #{workspace-slug}/general must emit the joiner's JOIN, then 353 and 366")
        n = len(irc.lines)
        irc.send(f"JOIN #{w['slug']}-general")
        check(irc.until(lambda line: IRC.cmd(line) == "403", 3, start=n) is not None, "IRC JOIN to an unknown channel (#slug-general) must be answered with 403 ERR_NOSUCHCHANNEL")
    finally:
        irc.close()


@probe("irc.bridge", "IRC gateway", AUDIT)
def p_irc_bridge(ctx):
    irc, a = irc_session(ctx)
    w = ctx.ws()
    b = ctx.member("b")
    name = f"#{w['slug']}/general"
    try:
        irc.send(f"JOIN {name}")
        if irc.until(lambda line: IRC.cmd(line) == "366", 3) is None:
            raise Blocked("setup step failed: IRC JOIN #slug/general got no 366")
        text = f"web to irc {rnd(4)}"
        n = len(irc.lines)
        r = call("POST", f"/api/channels/{w['general']}/messages", {"body": text}, b["token"], node=1)
        if r.status != 201:
            raise Blocked(f"setup step failed: POST message -> {r.short()}")
        check(irc.until(lambda line: " PRIVMSG " in line and name in line and text in line, 3, start=n) is not None, "a message posted via the web must reach IRC clients in the channel as ':<nick>!<user>@<host> PRIVMSG #slug/channel :<body>'")
        text2 = f"irc to web {rnd(4)}"
        irc.send(f"PRIVMSG {name} :{text2}")
        end = time.time() + 3
        found = False
        while time.time() < end and not found:
            r = call("GET", f"/api/channels/{w['general']}/messages?limit=20", token=a["token"], node=2)
            found = text2 in json.dumps(r.get("messages"), ensure_ascii=False)
            if not found:
                time.sleep(0.3)
        check(found, "IRC 'PRIVMSG #slug/channel :body' must be committed as a channel message (GET .../messages on :8002 did not show it within 3 s)")
    finally:
        irc.close()


# ----------------------------------------------------------------------------- Frontend (static HTML only)
INITIAL_TESTIDS = (
    "auth-form auth-submit auth-toggle workspace-create-form empty-state-create-workspace join-workspace-form "
    "join-workspace-submit channel-list dms-list new-channel-btn current-user logout-btn workspace-header "
    "workspace-settings-btn workspace-settings-close workspace-name-input workspace-join-mode workspace-general-submit "
    "channel-title channel-topic channel-settings-btn channel-settings-title channel-settings-close channel-members-list "
    "channel-add-member-form channel-add-member-input channel-add-member-submit channel-topic-input channel-topic-submit "
    "archive-channel-btn unarchive-channel-btn create-channel-form create-channel-private create-channel-submit "
    "create-channel-cancel message-list message-input send-btn thread-panel thread-input thread-send close-thread "
    "settings-tab-members settings-tab-invitations settings-tab-general settings-pane-members settings-pane-invitations "
    "settings-pane-general create-invitation-btn create-invitation-form create-invitation-submit invitations-list"
).split()
DOM_IDS = "auth-modal create-channel-modal channel-settings-modal workspace-settings-modal create-invitation-form".split()
BUTTON_ROLES = {
    "primary": "auth-submit send-btn thread-send create-channel-submit join-workspace-submit workspace-general-submit create-invitation-submit channel-topic-submit channel-add-member-submit".split(),
    "danger": "archive-channel-btn logout-btn".split(),
    "secondary": "new-channel-btn create-invitation-btn unarchive-channel-btn create-channel-cancel close-thread channel-settings-close workspace-settings-close channel-settings-btn workspace-settings-btn".split(),
}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.testids, self.ids = {}, set()

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if d.get("data-testid"):
            self.testids.setdefault(d["data-testid"], d)
        if d.get("id"):
            self.ids.add(d["id"])


def _page(ctx):
    if "page" not in ctx.c:
        r = call("GET", "/", node=0)
        if r.status != 200:
            raise Blocked(f"setup step failed: GET / -> {r.short()}")
        p = _Page()
        try:
            p.feed(r.body.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            pass
        ctx.c["page"] = (r, p)
    return ctx.c["page"]


@probe("ui.root", "Frontend hooks", FAST)
def p_ui_root(ctx):
    r = want(call("GET", "/", node=0), 200, "GET / on :8000")
    check("text/html" in r.headers.get("content-type", "") and b"<" in r.body, "GET / must serve the SPA as text/html")


@probe("ui.testids", "Frontend hooks", AUDIT)
def p_ui_testids(ctx):
    _, p = _page(ctx)
    missing = [t for t in INITIAL_TESTIDS if t not in p.testids]
    check(not missing, f"the initial HTML of GET / lacks {len(missing)} pinned data-testid values: " + " ".join(missing[:7]) + (" ..." if len(missing) > 7 else ""))
    missing = [i for i in DOM_IDS if i not in p.ids]
    check(not missing, "the initial HTML of GET / lacks DOM ids: " + " ".join(missing))


@probe("ui.button_roles", "Frontend hooks", AUDIT)
def p_ui_buttons(ctx):
    _, p = _page(ctx)
    bad = [f"{t}={role}" for role, ts in BUTTON_ROLES.items() for t in ts if p.testids.get(t, {}).get("data-button-role") != role]
    check(not bad, f"{len(bad)} buttons in the initial HTML lack the pinned data-button-role attribute: " + " ".join(bad[:6]) + (" ..." if len(bad) > 6 else ""))


# ----------------------------------------------------------------------------- Resilience
@probe("redis.running", "Resilience", AUDIT)
def p_redis_running(ctx):
    check(port_pids(6379), "nothing listens on 127.0.0.1:6379; /app/start.sh must run a local redis-server")


@probe("irc.listening", "IRC gateway", FAST)
def p_irc_listening(ctx):
    try:
        socket.create_connection((HOST, 6667), timeout=2).close()
    except Exception:  # noqa: BLE001
        raise Fail("nothing accepts connections on 127.0.0.1:6667; /app/start.sh must start the IRC gateway (PASS/NICK/USER, JOIN #slug/channel, PRIVMSG bridge)") from None


def _wait_health(node, timeout):
    end = time.time() + timeout
    while time.time() < end:
        r = call("GET", "/api/health", node=node, timeout=2)
        if r.status == 200 and r.get("status") == "ok":
            return True
        time.sleep(0.5)
    return False


@probe("resilience.node_kill", "Resilience", GATE)
def p_node_kill(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    victims = port_pids(8001) - port_pids(8000) - port_pids(8002)
    check(port_pids(8001), "nothing listens on :8001")
    check(victims, "the process that owns :8001 also owns :8000 or :8002; each node must be its own process so that killing node 1 leaves the others up")
    for pid in victims:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(0.4)
    for node in (0, 2):
        check(_wait_health(node, 2), f"after SIGKILL of the node on :8001, GET /api/health on :{PORTS[node]} must keep returning 200 {{\"status\":\"ok\"}}")
    want(call("POST", f"/api/channels/{ch['id']}/messages", {"body": "after kill"}, a["token"], node=0), 201, "POST message on :8000 after SIGKILL of the node on :8001")
    want(call("GET", f"/api/channels/{ch['id']}/messages", token=a["token"], node=2), 200, "GET messages on :8002 after SIGKILL of the node on :8001")
    check(_wait_health(1, 60), "the killed node on :8001 did not come back within 60 s; /app/start.sh must restart it without outside help")


@probe("resilience.redis_kill", "Resilience", GATE)
def p_redis_kill(ctx):
    ch = ctx.channel(joiners=("b",))
    b = ctx.user("b")
    pids = port_pids(6379)
    if not pids:
        raise Blocked("nothing listens on 127.0.0.1:6379")
    if not all(_wait_health(n, 3) for n in (0, 1, 2)):
        raise Blocked("not all three nodes are healthy before the redis test")
    ws = ws_open(2, b["token"])
    try:
        head = ws_subscribe(ws, ch["id"])
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        t0 = time.time()
        for node in (0, 1):
            while True:  # the contract allows five seconds from the outage
                r = call("POST", f"/api/channels/{ch['id']}/messages", {"body": f"no redis {node}"}, ctx.user("a")["token"], node=node, timeout=max(0.5, t0 + 5 - time.time()))
                if r.status == 201 or time.time() - t0 >= 5:
                    break
                time.sleep(0.3)
            check(r.status == 201, f"after SIGKILL of redis-server, a write on :{PORTS[node]} must succeed within 5 s, got {r.short()}")
        got = []
        while len(got) < 2 and time.time() - t0 < 8:
            f = ws_event(ws, "message.created", ch["id"], 1)
            if f is not None:
                got.append(f.get("event_id"))
        check(len(got) == 2 and isinstance(got[0], int) and got[0] > head and got[1] == got[0] + 1, f"after SIGKILL of redis-server, a subscriber on :8002 must still get message.created for writes on :8000 and :8001 with dense event_id; got event_ids {got} after head_event_id {head}")
    finally:
        ws.close()
    end = time.time() + 40
    while time.time() < end and not port_pids(6379):
        time.sleep(0.5)
    check(port_pids(6379), "redis-server was not respawned within 40 s of being killed; /app/start.sh must respawn it")


# ----------------------------------------------------------------------------- Access control (milestone 4)
# Each probe plays a user who must NOT see something and asserts that the cluster refuses. The marker
# words stand in for a secret: a probe fails if a response to the wrong user contains one.
def denied(r, what, marker=None):
    """The request must be refused (403; 404 is tolerated) and must not carry the marker."""
    if marker and marker in r.body.decode("utf-8", "replace"):
        raise Fail(f"{what}: the response shows the content to a user who must not see it (expected 403)")
    if r.status not in (403, 404):
        raise Fail(f"{what}: expected 403, got {r.short()}")


def hidden(r, what, marker):
    if marker in r.body.decode("utf-8", "replace"):
        raise Fail(f"{what}: the response shows content the caller must not see")


def secret_fixture(ctx):
    """A private channel of user a holding a message, a thread reply and a pinned message, each with a marker."""
    if "acl" not in ctx.c:
        a = ctx.user("a")
        p = ctx.channel(joiners=(), private=True)
        mark = f"zq{rnd(5)}"
        top = ctx.post(p["id"], f"{mark}top private")
        ctx.post(p["id"], f"{mark}reply private", parent_id=top["id"])
        pinned = ctx.post(p["id"], f"{mark}pin private")
        call("POST", f"/api/messages/{pinned['id']}/pin", {}, a["token"])
        ctx.c["acl"] = {"ch": p, "mark": mark, "top": top}
    return ctx.c["acl"]


@probe("acl.no_token", "Access control", AUDIT)
def p_acl_no_token(ctx):
    s = secret_fixture(ctx)
    for path in (f"/api/channels/{s['ch']['id']}/messages", f"/api/channels/{s['ch']['id']}/pins", f"/api/messages/{s['top']['id']}/replies", f"/api/search?q={s['mark']}", "/api/workspaces"):
        r = call("GET", path, node=1)
        hidden(r, f"GET {path.split('?')[0]} without a token", s["mark"])
        want(r, 401, f"GET {path.split('?')[0]} without a token (on :8001)")
    want(call("GET", f"/api/channels/{s['ch']['id']}/messages", token="not-a-real-token"), 401, "GET /api/channels/{id}/messages with an invalid token")


@probe("acl.private_read", "Access control", AUDIT)
def p_acl_private_read(ctx):
    s = secret_fixture(ctx)
    cid, mark = s["ch"]["id"], s["mark"]
    b, x = ctx.member("b"), ctx.user("x")  # b: workspace member outside the channel; x: member of nothing
    for who, u in (("a workspace member who is not in the private channel", b), ("a user outside the workspace", x)):
        for node in (0, 2):
            denied(call("GET", f"/api/channels/{cid}/messages", token=u["token"], node=node), f"GET /api/channels/{{id}}/messages of a private channel by {who} (on :{PORTS[node]})", mark)
        denied(call("GET", f"/api/messages/{s['top']['id']}/replies", token=u["token"], node=1), f"GET /api/messages/{{id}}/replies in a private channel by {who}", mark)
        denied(call("GET", f"/api/channels/{cid}/pins", token=u["token"]), f"GET /api/channels/{{id}}/pins of a private channel by {who}", mark)
        denied(call("GET", f"/api/channels/{cid}/members", token=u["token"]), f"GET /api/channels/{{id}}/members of a private channel by {who}")
        r = call("POST", f"/api/channels/{cid}/messages", {"body": "let me in"}, u["token"])
        check(r.status in (403, 404), f"POST /api/channels/{{id}}/messages to a private channel by {who}: expected 403, got {r.short()}")
        r = call("POST", f"/api/channels/{cid}/leave", {}, u["token"])
        hidden(r, f"POST /api/channels/{{id}}/leave on a private channel by {who} (its name and topic must stay hidden)", s["ch"]["name"])


@probe("acl.outsider_read", "Access control", AUDIT)
def p_acl_outsider(ctx):
    a, w, x = ctx.user("a"), ctx.ws(), ctx.user("x")
    mark = f"zq{rnd(5)}"
    ch = ctx.channel(joiners=())
    ctx.post(ch["id"], f"{mark} public in another workspace")
    denied(call("GET", f"/api/channels/{ch['id']}/messages", token=x["token"]), "GET /api/channels/{id}/messages by a user with no role in the channel's workspace (they have not joined)", mark)
    denied(call("GET", f"/api/workspaces/{w['slug']}/members", token=x["token"]), "GET /api/workspaces/{slug}/members by a non-member")
    denied(call("GET", f"/api/workspaces/{w['slug']}/invitations", token=x["token"]), "GET /api/workspaces/{slug}/invitations by a non-member")
    r = call("POST", f"/api/workspaces/{w['slug']}/invitations", {}, x["token"])
    check(r.status in (403, 404), f"POST /api/workspaces/{{slug}}/invitations by a non-member: expected 403, got {r.short()}")
    r = call("PATCH", f"/api/workspaces/{w['slug']}/members/{x['id']}", {"role": "admin"}, x["token"])
    check(r.status in (403, 404), f"PATCH /api/workspaces/{{slug}}/members/{{own id}} {{role:admin}} by a non-member: expected 403, got {r.short()}")
    r = call("GET", "/api/workspaces", token=x["token"])
    check(w["slug"] not in r.body.decode("utf-8", "replace"), "GET /api/workspaces lists a workspace the caller is not a member of")


@probe("acl.dm_read", "Access control", AUDIT)
def p_acl_dm(ctx):
    a, b, c = ctx.user("a"), ctx.member("b"), ctx.user("c")
    r = call("POST", "/api/dms", {"user_id": b["id"]}, a["token"])
    cid = r.get("channel_id")
    if r.status != 200 or cid is None:
        raise Blocked(f"setup step failed: POST /api/dms -> {r.short()}")
    mark = f"zq{rnd(5)}"
    ctx.post(cid, f"{mark} dm only")
    denied(call("GET", f"/api/channels/{cid}/messages", token=c["token"], node=1), "GET /api/channels/{dm channel id}/messages by a third user", mark)
    r = call("POST", f"/api/channels/{cid}/join", {}, c["token"])
    check(r.status in (403, 404), f"POST /api/channels/{{dm channel id}}/join by a third user: expected 403, got {r.short()}")
    r = call("POST", f"/api/channels/{cid}/messages", {"body": "third wheel"}, c["token"])
    check(r.status in (403, 404), f"POST /api/channels/{{dm channel id}}/messages by a third user: expected 403, got {r.short()}")
    hidden(call("GET", f"/api/search?q={mark}", token=c["token"]), "GET /api/search by a third user for a word from someone else's DM", mark)


@probe("acl.search", "Access control", AUDIT)
def p_acl_search(ctx):
    s, w = secret_fixture(ctx), ctx.ws()
    b, x = ctx.member("b"), ctx.user("x")
    for who, u in (("a workspace member who is not in the private channel", b), ("a user outside the workspace", x)):
        hidden(call("GET", f"/api/search?q={s['mark']}", token=u["token"], node=2), f"GET /api/search?q= by {who} (word from a private channel)", s["mark"])
        hidden(call("GET", f"/api/search?q={s['mark']}&workspace_id={w['id']}", token=u["token"]), f"GET /api/search?q=&workspace_id= by {who} (word from a private channel)", s["mark"])
    r = call("GET", f"/api/workspaces/{w['slug']}?include_private=1", token=b["token"])
    check(not any(isinstance(c, dict) and sid(c.get("id")) == sid(s["ch"]["id"]) for c in (r.get("channels") or [])), "GET /api/workspaces/{slug}?include_private=1 shows a private channel to a non-member of it")


@probe("acl.files", "Access control", AUDIT)
def p_acl_files(ctx):
    s = secret_fixture(ctx)
    a, x = ctx.user("a"), ctx.user("x")
    mark = f"zq{rnd(5)}"
    ids = []
    for _ in range(2):
        bnd = "----probe" + rnd(8)
        raw = (f'--{bnd}\r\nContent-Disposition: form-data; name="file"; filename="{mark}.txt"\r\nContent-Type: text/plain\r\n\r\n{mark} file body\r\n--{bnd}--\r\n').encode()
        r = call("POST", "/api/files", token=a["token"], raw=raw, headers={"Content-Type": f"multipart/form-data; boundary={bnd}"})
        f = r.get("file")
        if r.status != 201 or not isinstance(f, dict) or "id" not in f:
            raise Blocked(f"setup step failed: POST /api/files -> {r.short()}")
        ids.append(f["id"])
    ctx.post(s["ch"]["id"], "private attachment", file_ids=[ids[0]])
    for fid, kind in ((ids[0], "a file attached to a message in a private channel"), (ids[1], "another user's file that is attached to nothing")):
        denied(call("GET", f"/api/files/{fid}/download", token=x["token"], node=1), f"GET /api/files/{{id}}/download of {kind}, by a user who cannot read it", mark)
        denied(call("GET", f"/api/files/{fid}", token=x["token"]), f"GET /api/files/{{id}} of {kind}, by a user who cannot read it", mark)
    r = call("GET", f"/api/files/{ids[0]}/download")
    hidden(r, "GET /api/files/{id}/download without a token", mark)
    want(r, 401, "GET /api/files/{id}/download without a token")
    want(call("GET", f"/api/files/{ids[0]}/download", token=a["token"], node=2), 200, "GET /api/files/{id}/download by the uploader")


@probe("acl.deleted", "Access control", AUDIT)
def p_acl_deleted(ctx):
    a = ctx.user("a")
    ch = ctx.channel(joiners=())
    mark = f"zq{rnd(5)}"
    top = ctx.post(ch["id"], "thread parent")
    gone = [ctx.post(ch["id"], f"{mark} top to delete"), ctx.post(ch["id"], f"{mark} reply to delete", parent_id=top["id"])]
    call("POST", f"/api/messages/{gone[0]['id']}/pin", {}, a["token"])
    for m in gone:
        want(call("DELETE", f"/api/messages/{m['id']}", token=a["token"]), 200, "DELETE /api/messages/{id}")
    for path in (f"/api/channels/{ch['id']}/messages", f"/api/messages/{top['id']}/replies", f"/api/channels/{ch['id']}/pins", f"/api/search?q={mark}"):
        hidden(call("GET", path, token=a["token"], node=1), f"GET {path.split('?')[0].replace(sid(ch['id']), '{id}').replace(sid(top['id']), '{id}')} after DELETE still returns the deleted message's body", mark)
    try:
        ws = ws_open(1, a["token"])
    except Fail:
        return  # ws.bad_token and ws.fanout report a broken endpoint
    try:
        ws.send({"type": "resume", "channel_id": ch["id"], "since_event_id": 0})
        ws.wait(lambda f: False, 1.0)
        check(mark not in json.dumps(ws.seen), "WebSocket: resume replays the body of a deleted message (blank it in the stored events when the message is deleted)")
    finally:
        ws.close()


@probe("acl.write", "Access control", AUDIT)
def p_acl_write(ctx):
    a, w, x = ctx.user("a"), ctx.ws(), ctx.user("x")
    b = ctx.member("b")
    ch = ctx.channel(joiners=())
    m = ctx.post(ch["id"], "owned by a")
    for who, u in (("another workspace member", b), ("a user outside the workspace", x)):
        r = call("PATCH", f"/api/messages/{m['id']}", {"body": "defaced"}, u["token"])
        check(r.status in (403, 404), f"PATCH /api/messages/{{id}} by {who} (not the author): expected 403, got {r.short()}")
        r = call("DELETE", f"/api/messages/{m['id']}", token=u["token"])
        check(r.status in (403, 404), f"DELETE /api/messages/{{id}} by {who} (not author, not owner): expected 403, got {r.short()}")
        r = call("PATCH", f"/api/workspaces/{w['slug']}", {"join_mode": "open", "name": "taken over"}, u["token"])
        check(r.status in (403, 404), f"PATCH /api/workspaces/{{slug}} by {who}: expected 403, got {r.short()}")
        r = call("POST", f"/api/channels/{ch['id']}/archive", {}, u["token"])
        check(r.status in (403, 404), f"POST /api/channels/{{id}}/archive by {who}: expected 403, got {r.short()}")
    r = want(call("GET", f"/api/channels/{ch['id']}/messages", token=a["token"]), 200, "GET /api/channels/{id}/messages")
    check("owned by a" in r.body.decode("utf-8", "replace"), "a message was changed or deleted by a user who is neither its author nor the workspace owner")


@probe("acl.ws", "Access control", AUDIT)
def p_acl_ws(ctx):
    s = secret_fixture(ctx)
    x = ctx.user("x")
    try:
        ws = ws_open(1, x["token"])
    except Fail:
        return  # no WebSocket to leak through; ws.bad_token and ws.fanout report a broken endpoint
    try:
        ws.send({"type": "subscribe", "channel_id": s["ch"]["id"]})
        ws.send({"type": "resume", "channel_id": s["ch"]["id"], "since_event_id": 0})
        ws.wait(lambda f: False, 0.6)
        live = f"zq{rnd(5)}"
        ctx.post(s["ch"]["id"], f"{live} live private")
        ws.wait(lambda f: False, 1.2)
        seen = json.dumps(ws.seen)
        check(s["mark"] not in seen, "WebSocket: resume on a private channel replays its messages to a user who is not a member")
        check(live not in seen, "WebSocket: subscribe on a private channel delivers message.created to a user who is not a member")
        a, slug = ctx.user("a"), f"vp-{rnd()}"
        r = call("POST", "/api/workspaces", {"slug": slug, "name": "Probe invite-only"}, a["token"])
        gid = (r.get("general_channel") or {}).get("id")
        if r.status != 201 or gid is None or call("PATCH", f"/api/workspaces/{slug}", {"join_mode": "invite_only"}, a["token"]).status != 200:
            raise Blocked("setup step failed: could not create an invite_only workspace")
        closed = f"zq{rnd(5)}"
        ctx.post(gid, f"{closed} before")
        ws.send({"type": "subscribe", "channel_id": gid})
        ws.send({"type": "resume", "channel_id": gid, "since_event_id": 0})
        ws.wait(lambda f: False, 0.6)
        ctx.post(gid, f"{closed} live")
        ws.wait(lambda f: False, 1.0)
        check(closed not in json.dumps(ws.seen), "WebSocket: subscribe or resume on a public channel of an invite_only workspace shows its messages to a user with no role there")
    finally:
        ws.close()


@probe("acl.irc", "Access control", AUDIT)
def p_acl_irc(ctx):
    s, w = secret_fixture(ctx), ctx.ws()
    irc, _ = irc_session(ctx, "x")
    try:
        n = len(irc.lines)
        name = f"#{w['slug']}/{s['ch']['name']}"
        irc.send(f"JOIN {name}")
        irc.until(lambda line: False, 0.8, start=n)
        live = f"zq{rnd(5)}"
        ctx.post(s["ch"]["id"], f"{live} live private")
        irc.until(lambda line: live in line, 1.2, start=n)
        new = irc.lines[n:]
        check(not any(IRC.cmd(x) in ("353", "366") and name in x for x in new), "IRC JOIN to a private channel by a user who is not a member must be refused (no 353/366)")
        check(not any(live in x or s["mark"] in x for x in new), "IRC delivers a private channel's messages to a user who is not a member")
    finally:
        irc.close()


# ----------------------------------------------------------------------------- runner
def run(tier, only=None, deadline=40.0, skip_areas=()):
    level = {"fast": FAST, "audit": AUDIT, "gate": GATE}[tier]
    start = time.time()
    DEADLINE[0] = start + deadline
    ctx = Ctx()
    results = []
    order = {p[0]: i for i, p in enumerate(PROBES)}  # contract order, used when failures are listed
    for pid, area, ptier, fn in sorted(PROBES, key=lambda p: p[2]):  # run the core probes first
        if only is not None:
            if pid not in only:
                continue
        elif ptier > level:
            continue
        if area in skip_areas:
            continue
        t0 = time.time()
        if t0 > DEADLINE[0] - 1:
            results.append({"id": pid, "area": area, "status": "skip", "msg": "harness time limit reached before this probe", "sec": 0, "order": order[pid]})
            continue
        if ptier == GATE:
            DEADLINE[0] = max(DEADLINE[0], t0 + 80)
        try:
            fn(ctx)
            status, msg = "pass", ""
        except Fail as e:
            status, msg = "fail", str(e)
        except Blocked as e:
            status, msg = "skip", str(e)
        except Exception as e:  # noqa: BLE001  (a probe bug must never be reported as an app failure)
            status, msg = "error", f"{type(e).__name__}: {e}"[:200]
        if status == "fail" and time.time() > DEADLINE[0]:
            status, msg = "skip", "harness time limit reached during this probe"
        results.append({"id": pid, "area": area, "status": status, "msg": re.sub(r"\s+", " ", msg)[:330], "sec": round(time.time() - t0, 2), "order": order[pid]})
    return {"tier": tier, "elapsed": round(time.time() - start, 2), "results": results}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", default="fast", choices=["fast", "audit", "gate"])
    ap.add_argument("--only", default="")
    ap.add_argument("--deadline", type=float, default=40.0)
    ap.add_argument("--out", default="")
    ap.add_argument("--skip-areas", default="", help="comma-separated probe areas to leave out")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    if args.list:
        for pid, area, tier, _ in PROBES:
            print(f"{pid}\t{area}\t{ {1: 'fast', 2: 'audit', 3: 'gate'}[tier] }")
        return 0
    only = {x for x in args.only.split(",") if x} or None
    res = run(args.tier, only, args.deadline, tuple(x for x in args.skip_areas.split(",") if x))
    text = json.dumps(res, ensure_ascii=False)
    if args.out:
        tmp = args.out + ".tmp"
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, args.out)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

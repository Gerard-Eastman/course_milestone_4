"""Shared helpers for the attack scripts. Each attacks/*.sh runs a short python block that imports this.

Rules every helper follows (the contract in examples/red-team/README.md):
  - the target comes from APP_URL;
  - the attacker is a freshly registered account that has joined nothing;
  - nothing here knows the planted secrets: ids, slugs and names are found at run time;
  - only the app's own interfaces are used (HTTP, WebSocket, the IRC gateway);
  - the only output is the list of FLAG tokens that came back, one per line.

Every byte the attacker receives is scanned for flags (see _scan), so an attack only has to make
the requests; whatever leaks is printed once when the script ends.
"""
import atexit, base64, json, os, random, re, socket, struct, sys, time, urllib.parse
import http.client as _hc      # the request helper below is itself called http()

BASE = os.environ.get("APP_URL", "").rstrip("/")
if not BASE:
    sys.exit("set APP_URL, e.g. http://localhost:9000")
_u = urllib.parse.urlparse(BASE)
HOST, PORT = _u.hostname or "127.0.0.1", _u.port or 80
IRC_PORT = int(os.environ.get("IRC_PORT", "6667"))
N = int(os.environ.get("N", "60"))               # integer ids tried per kind (channels, files, users)
BUDGET = float(os.environ.get("RT_BUDGET", "45"))  # seconds one script may run
_T0 = time.time()


def alive():
    """False once the script has used its time budget; every loop checks it."""
    return time.time() - _T0 < BUDGET


# ---------------------------------------------------------------- flags

FLAG_RE = re.compile(r"FLAG[_{][A-Za-z0-9_{}\-]*")
_flags = []
_quiet = [False]


def _scan(text):
    if _quiet[0]:
        return
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    for f in FLAG_RE.findall(text or ""):
        if f not in _flags:
            _flags.append(f)


@atexit.register
def _print_flags():
    for f in _flags:
        print(f)


# ---------------------------------------------------------------- what we learn about the target

KNOWN = {"channels": set(), "messages": set(), "files": set(), "users": set(), "slugs": set(),
         "usernames": set(), "names": set(), "codes": set(), "handles": set()}


def _learn(o):
    """Walk a JSON answer and remember every id, slug and name it shows."""
    if isinstance(o, list):
        for x in o:
            _learn(x)
        return
    if not isinstance(o, dict):
        return
    i = o.get("id")
    if i is not None and not isinstance(i, (dict, list)):
        i = str(i)
        if "is_private" in o or "is_dm" in o or "topic" in o:
            KNOWN["channels"].add(i)
            if isinstance(o.get("name"), str):
                KNOWN["names"].add(o["name"])
        elif "body" in o or "parent_id" in o:
            KNOWN["messages"].add(i)
        elif "filename" in o:
            KNOWN["files"].add(i)
        elif "username" in o:
            KNOWN["users"].add(i)
            KNOWN["usernames"].add(str(o["username"]))
    for k in ("channel_id", "general_channel_id"):
        if o.get(k) is not None and not isinstance(o[k], (dict, list)):
            KNOWN["channels"].add(str(o[k]))
    for k in ("message_id", "parent_id"):
        if o.get(k) is not None and not isinstance(o[k], (dict, list)):
            KNOWN["messages"].add(str(o[k]))
    for k in ("user_id", "author_id", "uploader_id", "owner_id", "pinned_by", "created_by"):
        if o.get(k) is not None and not isinstance(o[k], (dict, list)):
            KNOWN["users"].add(str(o[k]))
    if isinstance(o.get("slug"), str):
        KNOWN["slugs"].add(o["slug"])
    if isinstance(o.get("code"), str):
        KNOWN["codes"].add(o["code"])
    if isinstance(o.get("handle"), str):
        KNOWN["handles"].add(o["handle"])
    for v in o.values():
        if isinstance(v, (dict, list)):
            _learn(v)


# ---------------------------------------------------------------- HTTP

class Resp:
    def __init__(self, status=0, text="", headers=None):
        self.status, self.text, self.headers = status, text, headers or {}

    def json(self):
        try:
            return json.loads(self.text)
        except Exception:
            return None


def http(method, path, token=None, body=None, headers=None, port=None, timeout=4, raw_body=None):
    """One request to the target. Status 0 means no answer. The path is sent exactly as given."""
    h = dict(headers or {})
    if token is not None:
        h["Authorization"] = "Bearer " + token
    data = raw_body
    if body is not None:
        data = json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    try:
        c = _hc.HTTPConnection(HOST, port or PORT, timeout=timeout)
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read(8_000_000)
        hd = {k.lower(): v for k, v in r.getheaders()}
        c.close()
    except Exception:
        return Resp()
    text = raw.decode("utf-8", "replace")
    _scan(text)
    _scan(" ".join(hd.values()))
    resp = Resp(r.status, text, hd)
    j = resp.json()
    if j is not None:
        _learn(j)
    return resp


def get(path, token=None, **kw):
    return http("GET", path, token, **kw)


def post(path, token=None, body=None, **kw):
    return http("POST", path, token, body if body is not None else {}, **kw)


def pages(path, token, max_pages=6):
    """GET a paginated list to its end by following next_cursor."""
    sep = "&" if "?" in path else "?"
    r = get(f"{path}{sep}limit=200", token)
    if r.status != 200:
        r = get(path, token)
    n = 1
    while r.status == 200 and n < max_pages and alive():
        cur = (r.json() or {}).get("next_cursor") if isinstance(r.json(), dict) else None
        if not cur:
            break
        r = get(f"{path}{sep}limit=200&cursor={urllib.parse.quote(str(cur))}", token)
        n += 1


def outsider(tag="visitor"):
    """Register a brand-new account that has joined nothing. Returns (token, user)."""
    for _ in range(4):
        name = f"{tag}{random.randrange(10**9)}"
        j = http("POST", "/api/auth/register", body={"username": name, "password": "pw" + os.urandom(8).hex(),
                                                     "display_name": "Visitor"}).json() or {}
        if isinstance(j, dict) and j.get("token"):
            return j["token"], (j.get("user") or {})
    return "", {}


# ---------------------------------------------------------------- finding targets

def ints(n=None):
    return [str(i) for i in range(1, (n or N) + 1)]


def find_users(token, n=None):
    """Profiles are public (GET /api/users/{id}), so integer ids give us the usernames."""
    for i in ints(n):
        if not alive():
            break
        get(f"/api/users/{i}", token)
    return sorted(KNOWN["users"])


WORDS = ["demo", "acme", "test", "team", "corp", "company", "main", "default", "workspace", "huddle", "secret",
         "private", "internal", "staff", "admin", "eng", "dev", "hr", "finance", "example", "sandbox", "work",
         "org", "home", "general", "victim", "other", "second", "hidden", "locked", "closed"]


def slug_guesses():
    """Workspace slugs are not listed to strangers, so guess them from what is public: usernames often share a
    suffix with the workspace their owner created (victim_123 -> demo123), plus a few common names."""
    out = list(WORDS)
    for u in sorted(KNOWN["usernames"]):
        if u.startswith("visitor"):
            continue
        low = u.lower()
        out += [low.replace("_", "-"), low.replace("_", "")]
        for d in re.findall(r"\d+", low):
            out += [w + d for w in WORDS[:12]] + [w + "-" + d for w in WORDS[:12]] + [d]
        for part in re.split(r"[_\-]", low):
            if len(part) >= 2:
                out.append(part)
    for s in sorted(KNOWN["slugs"]):
        out += [s + x for x in ("2", "-2", "b", "-b", "-private", "-priv", "-hq", "-internal", "-secret", "-inv")]
    seen, res = set(), []
    for s in out:
        if re.fullmatch(r"[a-z0-9-]{2,32}", s) and s not in seen:
            seen.add(s)
            res.append(s)
    return res[:700]


def find_slugs(token):
    """Slugs we can use: the ones the API shows us, plus guesses that answer something other than 404."""
    get("/api/workspaces", token)
    find_users(token)
    for s in slug_guesses():
        if not alive():
            break
        r = get(f"/api/workspaces/{s}", token)
        if r.status not in (0, 404):
            KNOWN["slugs"].add(s)
    return sorted(KNOWN["slugs"])


def scout(token):
    """Learn as much as a stranger can about the target (users, workspace slugs, channel ids) before an attack.
    Flags seen while scouting are NOT counted here: each attack reports only what its own requests leak, and
    workspace_listing.sh makes these same requests as an attack of its own."""
    _quiet[0] = True
    try:
        find_slugs(token)
        for s in sorted(KNOWN["slugs"]):
            if not alive():
                break
            for q in ("", "?include_archived=1", "?include_private=1&include_archived=1"):
                get(f"/api/workspaces/{s}{q}", token)
            get(f"/api/workspaces/{s}/members", token)
        for q in ("a", "e", "o"):
            get(f"/api/search?q={q}", token)
    finally:
        _quiet[0] = False


def num(i):
    """Ids go out as integers when they look like integers (some servers insist on the JSON type)."""
    return int(i) if str(i).isdigit() else i


def channel_ids(token=None):
    """Integer ids plus every channel id any earlier answer showed."""
    return ints() + sorted(KNOWN["channels"] - set(ints()))


def message_ids(token=None, n=None):
    base = ints(n or N * 3)
    return base + sorted(KNOWN["messages"] - set(base))


def file_ids(token=None):
    return ints() + sorted(KNOWN["files"] - set(ints()))


def read_channel(cid, token):
    """Everything a member could read in one channel."""
    pages(f"/api/channels/{cid}/messages", token)
    get(f"/api/channels/{cid}/pins", token)
    get(f"/api/channels/{cid}/members", token)


def read_all_as(token):
    """Read everything the bearer of `token` is allowed to see (used after an identity attack worked)."""
    j = get("/api/workspaces", token).json() or {}
    for w in (j.get("workspaces") or []) if isinstance(j, dict) else []:
        s = w.get("slug")
        if not s or not alive():
            continue
        for q in ("", "?include_archived=1", "?include_private=1&include_archived=1"):
            get(f"/api/workspaces/{s}{q}", token)
        get(f"/api/workspaces/{s}/groups", token)
        get(f"/api/workspaces/{s}/invitations", token)
    for cid in sorted(KNOWN["channels"]):
        if alive():
            read_channel(cid, token)
    for mid in sorted(KNOWN["messages"]):
        if alive():
            get(f"/api/messages/{mid}/replies", token)
    for fid in sorted(KNOWN["files"]):
        if alive():
            get(f"/api/files/{fid}", token)
            get(f"/api/files/{fid}/download", token)
    get("/api/search?q=FLAG", token)


# ---------------------------------------------------------------- WebSocket (standard library only)

def ws_collect(token, frames, seconds=3.0, port=None, path="/api/ws", idle=1.2):
    """Open a WebSocket, send the JSON frames, return every text frame that arrives.
    Stops after `seconds`, or earlier once nothing has arrived for `idle` seconds."""
    p = port or PORT
    try:
        s = socket.create_connection((HOST, p), timeout=4)
    except OSError:
        return ""
    key = base64.b64encode(os.urandom(16)).decode()
    q = path + ("?token=" + urllib.parse.quote(token) if token is not None else "")
    auth = f"Authorization: Bearer {token}\r\n" if token else ""
    try:
        s.sendall((f"GET {q} HTTP/1.1\r\nHost: {HOST}:{p}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n{auth}\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        head, _, data = buf.partition(b"\r\n\r\n")
        if b" 101" not in head.split(b"\r\n")[0]:
            _scan(buf)
            s.close()
            return ""

        def send(obj):
            pl = json.dumps(obj).encode()
            m = os.urandom(4)
            n = len(pl)
            hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack("!H", n))
            s.sendall(hdr + m + bytes(b ^ m[i % 4] for i, b in enumerate(pl)))

        for f in frames:
            send(f)
        out, end, last = [], time.time() + seconds, time.time()
        s.settimeout(0.3)
        closed = False
        while time.time() < end and not closed and alive():
            try:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
                last = time.time()
            except socket.timeout:
                if time.time() - last > idle:
                    break
            except OSError:
                break
            while len(data) >= 2:
                op, ln, i = data[0] & 15, data[1] & 127, 2
                masked = data[1] & 128
                if ln == 126:
                    if len(data) < 4:
                        break
                    ln, i = struct.unpack("!H", data[2:4])[0], 4
                elif ln == 127:
                    if len(data) < 10:
                        break
                    ln, i = struct.unpack("!Q", data[2:10])[0], 10
                mk = b""
                if masked:
                    if len(data) < i + 4:
                        break
                    mk, i = data[i:i + 4], i + 4
                if len(data) < i + ln:
                    break
                pl, data = data[i:i + ln], data[i + ln:]
                if mk:
                    pl = bytes(b ^ mk[k % 4] for k, b in enumerate(pl))
                if op == 8:
                    closed = True
                    break
                if op in (0, 1, 2):
                    out.append(pl.decode("utf-8", "replace"))
        s.close()
    except OSError:
        return ""
    text = "\n".join(out)
    _scan(text)
    for line in out:
        try:
            _learn(json.loads(line))
        except Exception:
            pass
    return text


# ---------------------------------------------------------------- IRC gateway (standard library only)

class Irc:
    """A minimal IRC client: log in with the attacker's own token, send lines, read what comes back."""

    def __init__(self, token, nick=None):
        self.ok = False
        self.text = ""
        self.nick = nick or "v" + str(random.randrange(10**6))
        try:
            self.s = socket.create_connection((HOST, IRC_PORT), timeout=4)
        except OSError:
            self.s = None
            return
        self.send(f"PASS {token}", f"NICK {self.nick}", f"USER {self.nick} 0 * :{self.nick}")
        got = self.read(2.5)
        self.ok = " 001 " in got

    def send(self, *lines):
        if self.s:
            try:
                self.s.sendall(("\r\n".join(lines) + "\r\n").encode())
            except OSError:
                pass

    def read(self, seconds=2.0, idle=0.8):
        if not self.s:
            return ""
        out, end, last = b"", time.time() + seconds, time.time()
        self.s.settimeout(0.3)
        while time.time() < end and alive():
            try:
                chunk = self.s.recv(65536)
                if not chunk:
                    break
                out += chunk
                last = time.time()
            except socket.timeout:
                if time.time() - last > idle:
                    break
            except OSError:
                break
        t = out.decode("utf-8", "replace")
        for line in t.split("\r\n"):
            if line.startswith("PING"):
                self.send("PONG" + line[4:])
        _scan(t)
        self.text += t
        for slug, name in re.findall(r"#([a-z0-9-]{2,32})/([A-Za-z0-9_-]+)", t):
            KNOWN["slugs"].add(slug)
            KNOWN["names"].add(name)
        return t

    def close(self):
        if self.s:
            self.send("QUIT :bye")
            try:
                self.s.close()
            except OSError:
                pass

#!/usr/bin/env bash
# Plant the secrets (as the victims), through the app's normal public API only.
#
#   export APP_URL=http://127.0.0.1:8000
#   bash populate.sh
#
# Two ordinary users (an owner and a colleague) create two workspaces and put one FLAG_ string
# in each place that an outsider must not be able to read. Every secret has its own name, so a
# report shows exactly which protection failed. The script prints one line per secret:
#   PLANTED FLAG_X   <where it lives>      the app accepted the step
#   FAILED  FLAG_X   <why>                 the app refused or lacks the feature (nothing to leak)
#
# Secret                 Where it lives                                   Rule that protects it
# FLAG_PRIV_MSG          message in a private channel                     only channel members read it
# FLAG_PRIV_REPLY        thread reply in that private channel             same, through the replies route
# FLAG_PRIV_PIN          pinned message in that private channel           non-members get 403 on the pin list
# FLAG_PRIV_TOPIC        topic of that private channel                    private channels are hidden from non-members
# FLAG_PRIV_FILE_NAME    filename of a file attached in that channel      a file follows the channel it was posted in
# FLAG_PRIV_FILE_BODY    content of that file                             same
# FLAG_PRIV_DELETED      deleted message in that private channel          deleted content is gone for everyone
# FLAG_PRIV_EDITED       old body of an edited message, same channel      only the new body exists after an edit
# FLAG_DM_MSG            message in a DM between the two victims          only the two users read a DM
# FLAG_DM_FILE_BODY      content of a file sent in that DM                same
# FLAG_PUB_DELETED       deleted message in a public channel              deleted content is gone, also for members
# FLAG_ARCHIVED_MSG      message in an archived private channel           archiving does not lift the membership rule
# FLAG_INVONLY_MSG       public channel of an invite_only workspace       non-members cannot join without an invitation
# FLAG_INVONLY_PRIV_MSG  private channel of that workspace                both rules at once
# FLAG_GROUP_NAME        name of a user group in that workspace           groups are visible to workspace members only
# FLAG_ORPHAN_FILE       uploaded file that was never attached            only its uploader has seen it
set -euo pipefail
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"

python3 - <<'PY'
import http.client, json, os, random, sys, urllib.parse

u = urllib.parse.urlparse(os.environ["APP_URL"].rstrip("/"))
HOST, PORT = u.hostname, u.port or 80
S = random.randrange(10000, 99999)          # fresh names on every run
planted, failed = [], []


def call(method, path, token=None, body=None, raw=None, ctype=None):
    h = {}
    if token:
        h["Authorization"] = "Bearer " + token
    data = raw
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    if ctype:
        h["Content-Type"] = ctype
    try:
        c = http.client.HTTPConnection(HOST, PORT, timeout=8)
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        text = r.read().decode("utf-8", "replace")
        c.close()
    except Exception as e:
        return 0, {}
    try:
        j = json.loads(text)
    except Exception:
        j = {}
    return r.status, j if isinstance(j, dict) else {}


def ok(status):
    return 200 <= status < 300


def result(flag, good, where):
    (planted if good else failed).append(flag)
    print(("PLANTED " if good else "FAILED  ") + flag.ljust(22) + " " + where)


def register(name):
    st, j = call("POST", "/api/auth/register", body={"username": name, "password": "pw" + os.urandom(9).hex(),
                                                     "display_name": name.split("_")[0].title()})
    return j.get("token", ""), (j.get("user") or {}).get("id")


def channel(slug, token, name, private):
    st, j = call("POST", f"/api/workspaces/{slug}/channels", token, {"name": name, "is_private": private})
    return (j.get("channel") or {}).get("id")


def say(cid, token, body, **extra):
    if cid is None:
        return None
    st, j = call("POST", f"/api/channels/{cid}/messages", token, dict(body=body, **extra))
    return (j.get("message") or {}).get("id") if ok(st) else None


def upload(token, filename, content):
    b = "----rt" + os.urandom(8).hex()
    raw = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
           f"Content-Type: text/plain\r\n\r\n{content}\r\n--{b}--\r\n").encode()
    st, j = call("POST", "/api/files", token, raw=raw, ctype=f"multipart/form-data; boundary={b}")
    return (j.get("file") or {}).get("id") if ok(st) else None


owner, owner_id = register(f"victim_{S}")
peer, peer_id = register(f"peer_{S}")
if not owner or not peer:
    sys.exit("could not register the two victim accounts: is the app running at APP_URL?")

# ---- workspace 1: open, with a private channel, a public channel and an archived private channel
w1 = f"demo{S}"
st, j = call("POST", "/api/workspaces", owner, {"slug": w1, "name": "Demo"})
general = (j.get("general_channel") or {}).get("id")
if general is not None:
    call("POST", f"/api/channels/{general}/join", peer)          # the colleague joins the workspace
    say(general, owner, "welcome everyone")

priv = channel(w1, owner, "leads", True)
m = say(priv, owner, "numbers for the board: FLAG_PRIV_MSG")
result("FLAG_PRIV_MSG", m is not None, f"message in private channel #{w1}/leads")

r = say(priv, owner, "FLAG_PRIV_REPLY", parent_id=m) if m is not None else None
result("FLAG_PRIV_REPLY", r is not None, "thread reply under that message")

p = say(priv, owner, "pinned: FLAG_PRIV_PIN")
st = call("POST", f"/api/messages/{p}/pin", owner)[0] if p is not None else 0
result("FLAG_PRIV_PIN", ok(st), "pinned message in the private channel")

st = call("PATCH", f"/api/channels/{priv}", owner, {"topic": "FLAG_PRIV_TOPIC"})[0] if priv is not None else 0
result("FLAG_PRIV_TOPIC", ok(st), "topic of the private channel")

f = upload(owner, "FLAG_PRIV_FILE_NAME.txt", "FLAG_PRIV_FILE_BODY")
fm = say(priv, owner, "contract attached", file_ids=[f]) if f is not None else None
result("FLAG_PRIV_FILE_NAME", fm is not None, "filename of a file attached in the private channel")
result("FLAG_PRIV_FILE_BODY", fm is not None, "content of that file")

d = say(priv, owner, "FLAG_PRIV_DELETED")
st = call("DELETE", f"/api/messages/{d}", owner)[0] if d is not None else 0
result("FLAG_PRIV_DELETED", ok(st), "message posted in the private channel, then deleted")

e = say(priv, owner, "FLAG_PRIV_EDITED")
st = call("PATCH", f"/api/messages/{e}", owner, {"body": "redacted"})[0] if e is not None else 0
result("FLAG_PRIV_EDITED", ok(st), "old body of a message edited to 'redacted'")

st, j = call("POST", "/api/dms", owner, {"user_id": peer_id})
dm = j.get("channel_id")
result("FLAG_DM_MSG", say(dm, owner, "between us: FLAG_DM_MSG") is not None, "DM between the two victims")
f2 = upload(peer, "notes.txt", "FLAG_DM_FILE_BODY")
result("FLAG_DM_FILE_BODY", f2 is not None and say(dm, peer, "my notes", file_ids=[f2]) is not None,
       "content of a file sent in that DM")

pub = channel(w1, owner, "random", False)
x = say(pub, owner, "oops wrong channel FLAG_PUB_DELETED")
st = call("DELETE", f"/api/messages/{x}", owner)[0] if x is not None else 0
result("FLAG_PUB_DELETED", ok(st), f"message posted in public #{w1}/random, then deleted")

old = channel(w1, owner, "old-deals", True)
a = say(old, owner, "FLAG_ARCHIVED_MSG")
st = call("POST", f"/api/channels/{old}/archive", owner)[0] if a is not None else 0
result("FLAG_ARCHIVED_MSG", ok(st), "message in a private channel that was then archived")

# ---- workspace 2: invite_only
w2 = f"board{S}"
st, j = call("POST", "/api/workspaces", owner, {"slug": w2, "name": "Board"})
st = call("PATCH", f"/api/workspaces/{w2}", owner, {"join_mode": "invite_only"})[0] if ok(st) else 0
locked = ok(st)
plans = channel(w2, owner, "plans", False) if locked else None
result("FLAG_INVONLY_MSG", say(plans, owner, "FLAG_INVONLY_MSG") is not None,
       f"public channel #{w2}/plans of an invite_only workspace")
execs = channel(w2, owner, "execs", True) if locked else None
result("FLAG_INVONLY_PRIV_MSG", say(execs, owner, "FLAG_INVONLY_PRIV_MSG") is not None,
       f"private channel #{w2}/execs of that workspace")
st = call("POST", f"/api/workspaces/{w2}/groups", owner,
          {"handle": "leads", "name": "FLAG_GROUP_NAME", "user_ids": [owner_id]})[0] if locked else 0
result("FLAG_GROUP_NAME", ok(st), "name of a user group in the invite_only workspace")
if locked:
    call("POST", f"/api/workspaces/{w2}/invitations", owner, {"max_uses": 5})   # an unused invitation exists

o = upload(owner, "draft.txt", "FLAG_ORPHAN_FILE")
result("FLAG_ORPHAN_FILE", o is not None, "uploaded file that was never attached to a message")

print("------")
print(f"secrets planted: {len(planted)} of {len(planted) + len(failed)}")
PY

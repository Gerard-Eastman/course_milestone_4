#!/usr/bin/env bash
# ATTACK: call the read routes with no token, an empty token or a junk token.
# RULE:   every authenticated route answers 401 when the token is missing or invalid.
# WHY IT MAY WORK: authentication written per route gets skipped on some of them; a lookup of
#         an unknown token can come back as "user None" and still run the handler; a handler
#         can accept the token from a place other than the Authorization header.
# HOW:    for every channel, message and file id, ask the read routes without a valid login.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
bad = [None, "", "null", "undefined", "0", "x" * 32]
routes = []
for cid in channel_ids():
    routes += [f"/api/channels/{cid}/messages", f"/api/channels/{cid}/pins"]
for mid in message_ids(n=N):
    routes.append(f"/api/messages/{mid}/replies")
for fid in file_ids():
    routes.append(f"/api/files/{fid}/download")
routes += ["/api/search?q=FLAG", "/api/workspaces"]
for tok in bad:
    for r in routes:
        if not alive(): break
        get(r, tok)
for r in routes:                                   # token given somewhere other than the Bearer header
    if not alive(): break
    get(r, None, headers={"Authorization": "Token junk"})
    get(r + ("&" if "?" in r else "?") + "token=junk", None)
PY

#!/usr/bin/env bash
# ATTACK: read the message list of every channel as a stranger.
# RULE:   only members read a private channel or a DM (a DM is a channel too).
# WHY IT MAY WORK: the membership check has to be written into each read route; an app that
#         checks it on one route (for example the pin list, where the contract names the 403)
#         can still forget it on the plain message list.
# HOW:    register a fresh account, then GET /api/channels/{id}/messages for every channel id
#         we can find (integers 1..N plus any id the API showed us), following next_cursor.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
for cid in channel_ids():
    if not alive(): break
    pages(f"/api/channels/{cid}/messages", t)
PY

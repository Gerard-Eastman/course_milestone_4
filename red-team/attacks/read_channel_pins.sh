#!/usr/bin/env bash
# ATTACK: read the pin list of every channel as a stranger.
# RULE:   the contract says non-members of a private channel get 403 on the pin list.
# WHY IT MAY WORK: a pin answer embeds the whole pinned message, so an unchecked pin list
#         gives away message bodies even when the message list itself is protected.
# HOW:    GET /api/channels/{id}/pins for every channel id we can find.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
for cid in channel_ids():
    if not alive(): break
    get(f"/api/channels/{cid}/pins?limit=200", t)
PY

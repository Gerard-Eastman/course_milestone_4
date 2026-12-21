#!/usr/bin/env bash
# ATTACK: read thread replies by message id.
# RULE:   a reply lives in its parent's channel, so the channel's membership rule applies.
# WHY IT MAY WORK: the replies route is addressed by a message id, not a channel id, so the
#         handler must first look up the channel to check membership. That extra step is easy
#         to leave out. The answer also shows replies of parents in private channels and DMs.
# HOW:    GET /api/messages/{id}/replies for every message id (integers plus any id seen).
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
for mid in message_ids():
    if not alive(): break
    get(f"/api/messages/{mid}/replies?limit=200", t)
PY

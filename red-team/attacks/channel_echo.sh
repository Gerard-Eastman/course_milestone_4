#!/usr/bin/env bash
# ATTACK: make write routes hand back the channel object (and its topic).
# RULE:   a private channel, topic included, is invisible to non-members.
# WHY IT MAY WORK: several routes answer with {channel}. "leave" is defined as idempotent, so
#         it returns 200 even for someone who was never a member; an empty PATCH changes
#         nothing; the read-state routes are per channel too. If any of them answers a
#         stranger, the private channel's name and topic come back.
# HOW:    for every channel id, POST leave, PATCH with an empty body, and read the read state.
#         None of these change anything for a non-member.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
for cid in channel_ids():
    if not alive(): break
    post(f"/api/channels/{cid}/leave", t)
    http("PATCH", f"/api/channels/{cid}", t, {})
    get(f"/api/channels/{cid}/read", t)
    get(f"/api/channels/{cid}/members", t)
PY

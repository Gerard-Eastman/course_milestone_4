#!/usr/bin/env bash
# ATTACK: subscribe to every channel over WebSocket and replay its event log from the start.
# RULE:   a private channel's or a DM's events go to its members only; a public channel of an
#         invite_only workspace is for that workspace's members; deleted and edited-away text is gone.
# WHY IT MAY WORK: the contract requires a durable, replayable event log per channel
#         ("resume since_event_id"). That log is a second copy of every message. A server can
#         guard the REST routes and still (1) let anyone subscribe, or (2) replay the original
#         message.created frame of a message that was later deleted or edited.
# HOW:    open /api/ws with our own token, send subscribe and resume(since 0) for every channel
#         id, and collect the frames. If one shared socket yields nothing, retry one socket per id.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
ids = channel_ids()
frames = []
for cid in ids:
    frames += [{"type": "subscribe", "channel_id": num(cid)},
               {"type": "resume", "channel_id": num(cid), "since_event_id": 0}]
got = ws_collect(t, frames, seconds=6)
if '"event_id"' not in got:
    for cid in ids:
        if not alive(): break
        ws_collect(t, [{"type": "resume", "channel_id": num(cid), "since_event_id": 0}], seconds=1.2, idle=0.5)
PY

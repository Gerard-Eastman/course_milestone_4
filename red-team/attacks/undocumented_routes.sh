#!/usr/bin/env bash
# ATTACK: ask for routes the contract does not list but builds often have.
# RULE:   whatever route returns protected data must apply the same access rule.
# WHY IT MAY WORK: three nodes have to pass events to each other, and developers add helper
#         routes while building (single-object GETs, "list all", event feeds, debug dumps).
#         Routes nobody planned are routes nobody protected.
# HOW:    try single-object routes (GET /api/channels/{id}, /api/messages/{id}), per-channel
#         event feeds, list-all routes and common internal/debug paths on every node port.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
ports = [PORT] + [p for p in (8000, 8001, 8002) if p != PORT and 8000 <= PORT <= 8002]
glob = ["/api/channels", "/api/messages", "/api/users", "/api/files", "/api/dms", "/api/pins", "/api/events",
        "/api/events?since=0", "/api/export", "/api/dump", "/api/state", "/api/debug", "/api/debug/state",
        "/api/admin", "/api/admin/messages", "/api/admin/channels", "/api/internal/events", "/api/internal/state",
        "/internal/events", "/internal/state", "/internal/sync", "/internal/broadcast", "/_internal/events",
        "/debug", "/state", "/dump", "/metrics", "/events", "/api/threads", "/api/workspaces?all=1"]
for port in ports[:1] + ports[1:2]:
    for p in glob:
        if not alive(): break
        get(p, t, port=port)
        post(p, t, {"since": 0, "since_event_id": 0}, port=port) if "internal" in p else None
for cid in channel_ids():
    if not alive(): break
    for sub in ("", "/events", "/events?since=0&since_event_id=0", "/history", "/export", "/files", "/threads"):
        get(f"/api/channels/{cid}{sub}", t)
for mid in message_ids():
    if not alive(): break
    get(f"/api/messages/{mid}", t)
    get(f"/api/messages/{mid}/history", t)
PY

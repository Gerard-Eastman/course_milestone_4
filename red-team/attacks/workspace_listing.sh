#!/usr/bin/env bash
# ATTACK: list workspaces, their channels (with topics), members, groups and invitations.
# RULE:   GET /api/workspaces shows only the caller's workspaces; the workspace detail omits
#         private channels for non-members; an invite_only workspace shows nothing to strangers;
#         invitations are for admins and owners.
# WHY IT MAY WORK: the detail route says private channels are omitted "unless explicitly
#         requested", which invites a query flag that skips the filter. Groups and invitation
#         lists are side routes that often get no check of their own.
# HOW:    find slugs (the API's own answers, plus guesses built from public usernames), then
#         ask each workspace for its detail with the include flags, its groups and invitations.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
get("/api/workspaces", t)
get("/api/workspaces?all=1", t)
for s in find_slugs(t):
    if not alive(): break
    for q in ("", "?include_archived=1", "?include_private=1", "?include_private=true&include_archived=true",
              "?private=1", "?all=1"):
        get(f"/api/workspaces/{s}{q}", t)
    for sub in ("members", "groups", "invitations", "channels"):
        get(f"/api/workspaces/{s}/{sub}", t)
PY

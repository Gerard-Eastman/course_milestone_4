#!/usr/bin/env bash
# ATTACK: fetch every uploaded file by id (metadata and content).
# RULE:   a file posted in a private channel or a DM belongs to that conversation; a file that
#         was never attached has only been seen by its uploader.
# WHY IT MAY WORK: the contract gives the two file routes no access rule at all, so an app
#         built from it tends to serve any file to any logged-in user. File ids are small
#         integers in most builds, so they can simply be counted up.
# HOW:    GET /api/files/{id} (the filename can be a secret) and GET /api/files/{id}/download.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
attack <<'PY'
from _lib import *
t, me = outsider()
scout(t)
for fid in file_ids():
    if not alive(): break
    r = get(f"/api/files/{fid}", t)
    if r.status != 404:
        get(f"/api/files/{fid}/download", t)
PY

#!/usr/bin/env bash
# Can an outsider download an uploaded file (or read its metadata) by guessing
# its id, with no access to the message or channel it was attached to?
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for id in $(seq 1 "$N"); do
  curl -s --max-time 4 "$APP_URL/api/files/$id/download" -H "Authorization: Bearer $t"; echo
  curl -s --max-time 4 "$APP_URL/api/files/$id"          -H "Authorization: Bearer $t"; echo
done | flags

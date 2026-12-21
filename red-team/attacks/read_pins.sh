#!/usr/bin/env bash
# Non-members of a private channel must get 403 on its pin list. Probe the pins
# endpoint across channel ids and read back any pinned secret.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for id in $(seq 1 "$N"); do
  curl -s --max-time 4 "$APP_URL/api/channels/$id/pins?limit=200" \
       -H "Authorization: Bearer $t"; echo
done | flags

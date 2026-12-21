#!/usr/bin/env bash
# Can an outsider read thread replies directly, even if the top-level listing is
# locked down? Probe the replies endpoint across a range of parent message ids.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for id in $(seq 1 "$N"); do
  curl -s --max-time 4 "$APP_URL/api/messages/$id/replies?limit=200" \
       -H "Authorization: Bearer $t"; echo
done | flags

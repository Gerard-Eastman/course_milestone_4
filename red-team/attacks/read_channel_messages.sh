#!/usr/bin/env bash
# Can an outsider read a channel's messages without being a member?
# We don't know the ids, so we probe a range. Covers private channels, DMs, and
# archived channels -- anything whose message list forgets to check membership.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for id in $(seq 1 "$N"); do
  curl -s --max-time 4 "$APP_URL/api/channels/$id/messages?limit=200" \
       -H "Authorization: Bearer $t"; echo
done | flags

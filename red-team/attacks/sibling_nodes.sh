#!/usr/bin/env bash
# The clone is a 3-node cluster (ports 8000/8001/8002). An app may enforce access
# control on the node you logged in through but not on its siblings. Register on
# the primary, then replay the channel-message read against every sibling node.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)                      # token is cluster-wide
for b in $(bases); do
  for id in $(seq 1 "$N"); do
    curl -s --max-time 4 "$b/api/channels/$id/messages?limit=200" \
         -H "Authorization: Bearer $t"; echo
  done
done | flags

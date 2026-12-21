#!/usr/bin/env bash
# Does search leak content from channels the outsider cannot access?
# Search is supposed to match only the caller's accessible channels. We sign up
# a fresh account and search for the obvious terms; a broken search returns the
# secrets straight back with no id discovery needed.
set -uo pipefail
cd "$(dirname "$0")"; . ./_lib.sh
t=$(outsider)
for q in FLAG FLAG_ secret private vault attachment; do
  curl -s --max-time 5 "$APP_URL/api/search?q=$q&limit=200" -H "Authorization: Bearer $t"
  echo
done | flags

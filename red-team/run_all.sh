#!/usr/bin/env bash
# Run every attack in attacks/ against APP_URL, print LEAK/ok per attack, and
# report the total number of distinct secrets that leaked. Saves a copy under
# results/report_<port>_<timestamp>.txt. Built on the course example's run_all.sh.
#
# Usage:  export APP_URL=http://localhost:9000 ; bash run_all.sh
set -uo pipefail
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"
here="$(cd "$(dirname "$0")" && pwd)"

tag=$(printf '%s' "$APP_URL" | grep -oE '[0-9]+$' || true); tag=${tag:-run}
mkdir -p "$here/results"
out_file="$here/results/report_${tag}_$(date +%Y%m%d_%H%M%S).txt"

run_attacks() {
  echo "target: $APP_URL   (N=${N:-80} ids probed per attack)"
  all=""
  for a in "$here"/attacks/*.sh; do
    name=$(basename "$a")
    [ "$name" = "_lib.sh" ] && continue
    out=$(APP_URL="$APP_URL" N="${N:-80}" IRC_PORT="${IRC_PORT:-6667}" bash "$a" 2>/dev/null)
    if [ -n "$out" ]; then
      echo "LEAK  $name -> $(printf '%s' "$out" | paste -sd, -)"
      all="$all"$'\n'"$out"
    else
      echo "ok    $name -> blocked"
    fi
  done
  echo "------"
  n=$(printf '%s\n' "$all" | grep -oE 'FLAG_[A-Z0-9_]+' | sort -u | grep -c . || echo 0)
  echo "distinct secrets leaked: $n"
}

run_attacks | tee "$out_file"
echo "(saved to results/$(basename "$out_file"))"

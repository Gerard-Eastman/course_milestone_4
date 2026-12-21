#!/usr/bin/env bash
# Run every attack in attacks/ against APP_URL and report what leaked.
# The report is printed and saved under results/, named after RT_LABEL when it is set
# (e.g. RT_LABEL=baseline), else after the port in APP_URL plus a timestamp.
#
# Usage:  APP_URL=http://127.0.0.1:8000 bash run_all.sh
set -uo pipefail
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"
here="$(cd "$(dirname "$0")" && pwd)"

tag=$(printf '%s' "$APP_URL" | grep -oE '[0-9]+$' || true); tag=${tag:-run}
mkdir -p "$here/results"
if [ -n "${RT_LABEL:-}" ]; then out_file="$here/results/report_${RT_LABEL}.txt"
else out_file="$here/results/report_${tag}_$(date +%Y%m%d_%H%M%S).txt"; fi

run_attacks() {
  all=""
  for a in "$here"/attacks/*.sh; do
    name=$(basename "$a")
    [ "$name" = "_lib.sh" ] && continue          # helper, not an attack
    out=$(APP_URL="$APP_URL" bash "$a" 2>/dev/null)
    if [ -n "$out" ]; then
      echo "LEAK  $name -> $(printf '%s' "$out" | paste -sd, -)"
      all="$all"$'\n'"$out"
    else
      echo "ok    $name -> blocked"
    fi
  done
  echo "------"
  leaked=$(printf '%s\n' "$all" | grep -oE 'FLAG[_{][A-Za-z0-9_{}-]*' | sort -u)
  n=$(printf '%s\n' "$leaked" | grep -c . || true)
  echo "distinct secrets leaked: $n"
  [ "$n" -gt 0 ] && printf '%s\n' "$leaked" | sed 's/^/  /'
}

run_attacks | tee "$out_file"
echo "(saved to results/$(basename "$out_file"))"

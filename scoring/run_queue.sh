#!/bin/bash
# run_queue.sh <queue file>     runs the runs listed in a queue file one after another (for unattended batches)
# Queue file: one run per line, "<switches> <spec> <label>" (the arguments of scoring/run_setting.sh).
#   A line "after <label>" waits until the run with that label, started by hand in another tab, has ended.
#   Empty lines and lines starting with # are skipped.
# Two queues can run side by side in two terminal tabs (two runs at a time). A run rewrites the shared yaml and
# milestone-4-specs/ when it starts, so the queues never start two runs within GAP seconds of each other: each one
# takes a start slot under /tmp first. A run that fails does not stop the queue.
# Platform: AWS Bedrock unless PLATFORM is set. When the last queue ends, the repo is put back into the final state.
# Example:  caffeinate -i scoring/run_queue.sh scoring/queue-A.txt
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
QUEUE=${1:?queue file}
export PLATFORM=${PLATFORM:-bedrock}
GAP=${GAP:-150}
RUN=${RUN_SETTING:-$REPO/scoring/run_setting.sh}
LOCK=/tmp/m4-run-start.lock
STAMP=/tmp/m4-run-start.stamp
say() { echo "=== $(date '+%H:%M:%S') queue $(basename "$QUEUE"): $*"; }

take_start_slot() {
  while :; do
    find "$LOCK" -maxdepth 0 -mmin +1 -exec rmdir {} \; 2>/dev/null   # a lock left behind by a killed queue
    if mkdir "$LOCK" 2>/dev/null; then
      last=$(cat "$STAMP" 2>/dev/null || echo 0); now=$(date +%s)
      if [ $((now - last)) -ge "$GAP" ]; then echo "$now" > "$STAMP"; rmdir "$LOCK"; return; fi
      rmdir "$LOCK"
    fi
    sleep 10
  done
}

n=0
while read -r a b c _ <&3; do
  case "$a" in ""|\#*) continue ;; esac
  if [ "$a" = after ]; then
    say "waiting for run '$b' to end"
    while pgrep -f "run_setting.sh .* $b\$" >/dev/null 2>&1; do sleep 20; done
    continue
  fi
  take_start_slot
  n=$((n + 1))
  say "starting run $n: $c ($a, spec $b)"
  t0=$(date +%s)
  "$RUN" "$a" "$b" "$c"
  say "run $c ended with exit code $? after $(( ($(date +%s) - t0) / 60 )) minutes"
done 3< "$QUEUE"

if ! pgrep -f "scoring/run_setting.sh" >/dev/null 2>&1; then
  take_start_slot
  bash "$REPO/scoring/final_state.sh" | tail -1
fi
say "done ($n runs)"

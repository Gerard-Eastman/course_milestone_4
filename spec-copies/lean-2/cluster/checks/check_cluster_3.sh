#!/bin/bash
# usage: bash /spec/cluster/checks/check_cluster_3.sh
# Checks all of component D: D1-D5 (node kills), D6-D11 (Redis), then D12-D13: 300 concurrent posts from 6 writers
# (2 per node) into 2 channels, 9 sockets (3 per node) on both channels: all 201, dense event_ids, latency
# median <= 300 ms, p95 <= 800 ms, <= 1% missing. Prints FAIL lines and one RESULT line within 27 s.
# Starts or restarts the cluster when /app changed. Leaves the cluster healthy (waits for every respawn).
. "$(dirname "$0")/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
D=$(dirname "$0")
exec "$PY" "$D/../../common/run_checks.py" \
  --part "$D/check_cluster.py" "D1-D5" 4 \
  --part "$D/check_cluster.py" "D6-D11" 2 \
  --part "$D/check_cluster.py" "D12-D13" 2 -- "$@"

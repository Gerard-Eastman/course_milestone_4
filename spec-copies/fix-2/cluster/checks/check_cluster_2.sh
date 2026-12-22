#!/bin/bash
# usage: bash /spec/cluster/checks/check_cluster_2.sh
# Checks cluster stages D.1-D.2: first D1-D5 (node kills, as check_cluster_1.sh), then D6-D11: Redis on 6379, the
# notifier (PUBLISH/SUBSCRIBE huddle), kill -9 of the owner of :6379, then the check holds :6379 for 2 s (writes,
# delivery and density during the outage), respawn and re-subscribe. Prints FAIL lines and one RESULT line within 27 s.
# Starts or restarts the cluster when /app changed. Leaves the cluster healthy (waits for every respawn).
. "$(dirname "$0")/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
D=$(dirname "$0")
exec "$PY" "$D/../../common/run_checks.py" \
  --part "$D/check_cluster.py" "D1-D5" 3 \
  --part "$D/check_cluster.py" "D6-D11" 2 -- "$@"

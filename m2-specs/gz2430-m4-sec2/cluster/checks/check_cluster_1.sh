#!/bin/bash
# usage: bash /spec/cluster/checks/check_cluster_1.sh
# Checks cluster stage D.1 (D1-D5): kill -9 of the owner of :8000, then :8001, then :8002; each time the other two
# serve and the killed node comes back. Prints FAIL lines and one RESULT line within 27 s.
# Starts or restarts the cluster when /app changed. Leaves the cluster healthy (waits for every respawn).
. "$(dirname "$0")/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
D=$(dirname "$0")
exec "$PY" "$D/../../common/run_checks.py" \
  --part "$D/check_cluster.py" "D1-D5" 1 -- "$@"

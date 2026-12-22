#!/bin/bash
# usage: bash /spec/clients/checks/check_clients_7.sh
# Checks web UI stages E.4-E.7: + msgs.js messages, threads, reactions, live updates (E40-E65), cumulative.
# Drives headless Chromium at 1280x900. Prints FAIL/SKIP lines and one RESULT line within 27 s.
# Starts or restarts the cluster when /app changed (edits under /app/static need no restart).
. "$(dirname "$0")/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
D=$(dirname "$0")
exec "$PY" "$D/../../common/run_checks.py" --scope "M0-1-M0-4,R1-R11,E40-E65" \
  --part "$D/check_clients_ui.py" "E40-E65" 1 -- "$@"

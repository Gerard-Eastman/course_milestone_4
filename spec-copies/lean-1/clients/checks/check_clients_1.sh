#!/bin/bash
# usage: bash /spec/clients/checks/check_clients_1.sh
# Checks clients stage 1: E1-E5 (message edit and delete, their events).
# Prints FAIL/SKIP lines and one RESULT line within 27 s. Starts or restarts the cluster when /app changed.
D=$(dirname "$0")
. "$D/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
exec "$PY" "$D/../../common/run_checks.py" --part "$D/check_clients_irc.py" "E1-E5" 1 -- "$@"

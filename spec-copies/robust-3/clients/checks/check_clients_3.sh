#!/bin/bash
# usage: bash /spec/clients/checks/check_clients_3.sh
# Checks clients stages 1-3: E1-E25 (edit/delete, IRC gateway, IRC bridge both ways, dense event_ids, a killed HTTP node).
# Prints FAIL/SKIP lines and one RESULT line within 27 s. Starts or restarts the cluster when /app changed.
D=$(dirname "$0")
. "$D/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
exec "$PY" "$D/../../common/run_checks.py" --part "$D/check_clients_irc.py" "E1-E25" 1 -- "$@"

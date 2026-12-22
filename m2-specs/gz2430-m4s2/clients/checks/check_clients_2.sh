#!/bin/bash
# usage: bash /spec/clients/checks/check_clients_2.sh
# Checks clients stages 1-2: E1-E19 (edit/delete, then the IRC gateway: process, registration, commands).
# Prints FAIL/SKIP lines and one RESULT line within 27 s. Starts or restarts the cluster when /app changed.
D=$(dirname "$0")
. "$D/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
exec "$PY" "$D/../../common/run_checks.py" --part "$D/check_clients_irc.py" "E1-E19" 1 -- "$@"

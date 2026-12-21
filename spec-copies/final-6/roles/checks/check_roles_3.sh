#!/bin/bash
# usage: bash /spec/roles/checks/check_roles_3.sh
# Checks roles stages 1-3: M0-1-M0-4,R1-R11,A1-A11,A13-A25,A29,A30.
# Prints FAIL/SKIP lines and one RESULT line within 27 s. Starts or restarts the cluster when /app changed.
D=$(dirname "$0")
. "$D/lib.sh"
exec "$PY" "$D/../../common/run_checks.py" --scope "M0-1-M0-4,R1-R11,A1-A11,A13-A25,A29,A30" \
  --part "$D/check_roles.py" "M0-1-M0-4,R1-R11,A1-A11,A13-A25,A29,A30" 1

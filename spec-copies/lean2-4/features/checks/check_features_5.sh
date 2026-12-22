#!/bin/bash
# usage: bash /spec/features/checks/check_features_5.sh
# Checks features stages 1-5 (+ profiles and user.updated): C1-C33, and R1, R2, R8 on the C endpoints built so far.
# Prints FAIL/SKIP lines and one RESULT line within 27 s. Starts or restarts the cluster when /app changed.
. "$(dirname "$0")/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
D=$(dirname "$0")
exec "$PY" "$D/../../common/run_checks.py" --scope "M0-1-M0-4,R1-R11,C1-C33" \
  --part "$D/check_features.py" "R1,R2,R8,C1-C33" 1 -- "$@"

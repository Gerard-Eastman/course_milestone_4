#!/bin/bash
# usage: bash /spec/security/checks/check_security_1.sh
# Checks the access rules S1-S4 (files, leave, deleted text in the event log, WebSocket subscribe / resume), then
# re-checks the earlier rules they touch: C8-C13 (files), B11 (leave) and B37-B50 (WebSocket events).
# Prints FAIL/SKIP lines and one RESULT line within 27 s. Starts or restarts the cluster when /app changed.
D=$(dirname "$0")
. "$D/lib.sh"
export CHECK_FEEDBACK="$FEEDBACK"
exec "$PY" "$D/../../common/run_checks.py" --scope "M0-1-M0-4,R1-R11,A1-A40,B1-B57,C1-C33,S1-S4" \
  --part "$D/check_security.py" "S1-S4" 2 \
  --part "$D/../../features/checks/check_features.py" "C8-C13" 1 \
  --part "$D/../../channels/checks/check_channels.py" "B11" 1 \
  --part "$D/../../channels/checks/check_events.py" "M0-3,B37-B50" 2:15 -- "$@"

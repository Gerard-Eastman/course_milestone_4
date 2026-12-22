#!/bin/bash
# usage: bash /spec/channels/checks/check_channels_4.sh
# Checks channels stages 1-4: R1-R11 and B1-B57, REST checks first, then the WebSocket checks.
# Prints FAIL/SKIP lines and one RESULT line within 27 s. Starts or restarts the cluster when /app changed.
D=$(dirname "$0")
. "$D/lib.sh"
exec "$PY" "$D/../../common/run_checks.py" --scope "M0-1-M0-4,R1-R11,A1-A40,B1-B57" \
  --part "$D/check_channels.py" "R1-R11,B1-B36,B42,B43,B51-B57" 2 \
  --part "$D/../../roles/checks/check_roles.py" "B2,B4,B5,B12,B13,B14" 1 \
  --part "$D/check_events.py" "M0-3,B37-B50" 2:15

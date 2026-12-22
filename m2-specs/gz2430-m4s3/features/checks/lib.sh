#!/bin/bash
# Shared settings for the checks in this folder. Sourced by every check_*.sh here; never run directly.
FEEDBACK=verbose
export CHECK_FEEDBACK="$FEEDBACK" PYTHONDONTWRITEBYTECODE=1
if [ -n "$CHECK_PY" ]; then PY="$CHECK_PY"
elif [ -x /opt/test-venv/bin/python ]; then PY=/opt/test-venv/bin/python
else PY=python3; fi

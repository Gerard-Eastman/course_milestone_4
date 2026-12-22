#!/bin/bash
# restart.sh - restart the /app cluster after a code change. Linux/container only.
#   1. stop the old cluster ONLY by PID: the supervisor from $DATA_DIR/supervisor.pid (SIGTERM; after 3 s SIGKILL
#      for it and its direct children if still alive), then whatever still listens on ports BASE..BASE+2, 6379 and 6667 (IRC)
#      (found with `ss -ltnp`) plus its parent chain. Never by name.
#   2. wait (<=5 s) until those ports are free
#   3. syntax-check /app/*.py (compile() in memory); on error print it and exit 1 (cluster stays stopped)
#   4. cd /app && nohup ./start.sh >/tmp/start.log 2>&1 &   (in its own session, so a 30 s step kill spares it)
#   5. poll GET /api/health on the 3 nodes (<=12 s), touch /tmp/spec_cluster_started
# Prints ONE line: "cluster restarted: nodes 0,1,2 healthy", or the failure (+ last 5 lines of /tmp/start.log).
# Env overrides (defaults = the grader's layout): APP_DIR=/app DATA_DIR=$APP_DIR/data CHECK_PORT_BASE=8000
#   REDIS_PORT=6379 PYTHON=python3 CHECK_START_LOG=/tmp/start.log CHECK_MARKER=/tmp/spec_cluster_started
#   CHECK_RESTART_ANY_OS=1 (tests only: allow running off Linux)

APP="${APP_DIR:-/app}"
DATA="${DATA_DIR:-$APP/data}"
BASE="${CHECK_PORT_BASE:-${PORT_BASE:-8000}}"
RPORT="${REDIS_PORT:-6379}"
PY="${PYTHON:-python3}"
LOG="${CHECK_START_LOG:-/tmp/start.log}"
MARKER="${CHECK_MARKER:-/tmp/spec_cluster_started}"
PORTS="$BASE $((BASE + 1)) $((BASE + 2)) $RPORT 6667"

if [ "$(uname -s)" != "Linux" ] && [ -z "$CHECK_RESTART_ANY_OS" ]; then
  echo "restart.sh: Linux/container only (this is $(uname -s)); start the cluster yourself"
  exit 2
fi
if ! command -v ss >/dev/null 2>&1; then
  echo "restart.sh: 'ss' (iproute2) not found; cannot find port owners"
  exit 1
fi

# our own ancestors (this script, the check, the agent's shell...) are never killed
ANC=" "
p=$$
while [ -n "$p" ] && [ "$p" -gt 1 ] 2>/dev/null; do
  ANC="$ANC$p "
  if [ -r "/proc/$p/status" ]; then
    p=$(awk '/^PPid:/{print $2}' "/proc/$p/status")
  else
    p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ')
  fi
done

ppid_of() {
  if [ -r "/proc/$1/status" ]; then awk '/^PPid:/{print $2}' "/proc/$1/status"
  else ps -o ppid= -p "$1" 2>/dev/null | tr -d ' '; fi
}

# lines of `ss -Hltn[p]` whose local address ends with :$1
listen_lines() {
  ss -Hltn"$2" 2>/dev/null | awk -v p=":$1" '{ n = length($4) - length(p); if (n >= 0 && substr($4, n + 1) == p) print }'
}
port_pids() { listen_lines "$1" p | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u; }
busy_ports() {
  b=""
  for pt in $PORTS; do [ -n "$(listen_lines "$pt")" ] && b="$b$pt "; done
  echo "$b"
}

safe_kill() {  # safe_kill SIG pid...  (skips pid <= 1, non-numbers and our ancestors)
  sig=$1; shift
  for pid in "$@"; do
    case "$pid" in ''|*[!0-9]*) continue ;; esac
    [ "$pid" -le 1 ] && continue
    case "$ANC" in *" $pid "*) continue ;; esac
    kill "-$sig" "$pid" 2>/dev/null
  done
}

alive() {  # running and not a zombie (a non-reaping PID 1 leaves zombies behind)
  kill -0 "$1" 2>/dev/null || return 1
  if [ -r "/proc/$1/stat" ]; then st=$(sed 's/.*) //' "/proc/$1/stat" | cut -c1)
  else st=$(ps -o stat= -p "$1" 2>/dev/null | tr -d ' ' | cut -c1); fi
  [ "$st" != "Z" ]
}
alive_any() { for pid in "$@"; do alive "$pid" && return 0; done; return 1; }

children_of() {  # direct children of PID $1, by parent PID (never by name)
  if command -v ps >/dev/null 2>&1; then
    ps -A -o pid=,ppid= 2>/dev/null | awk -v p="$1" '$2 == p {print $1}'
  else
    for st in /proc/[0-9]*/status; do
      [ "$(awk '/^PPid:/{print $2}' "$st" 2>/dev/null)" = "$1" ] && { d=${st%/status}; echo "${d#/proc/}"; }
    done
  fi
}

START=$SECONDS

# 1a. supervisor from the pid file
SPID=""
if [ -f "$DATA/supervisor.pid" ]; then
  SPID=$(tr -dc '0-9' < "$DATA/supervisor.pid" | cut -c1-10)
  if [ -n "$SPID" ] && alive "$SPID"; then
    KIDS=$(children_of "$SPID" | tr '\n' ' ')
    safe_kill TERM "$SPID"
    while alive_any "$SPID" && [ $((SECONDS - START)) -lt 3 ]; do sleep 0.2; done
    # still shutting down after 3 s (e.g. a node waiting for a hung request): kill it and its children,
    # so the new supervisor does not find the old one still running
    if alive_any $SPID $KIDS; then
      safe_kill KILL $SPID $KIDS
      i=0
      while alive_any $SPID $KIDS && [ $i -lt 5 ]; do sleep 0.2; i=$((i + 1)); done
    fi
  fi
fi

# 1b. whatever still listens on our ports, plus its parent chain (an old supervisor that would respawn it)
VICTIMS=""
for pt in $PORTS; do
  for pid in $(port_pids "$pt"); do
    q=$pid; depth=0
    while [ -n "$q" ] && [ "$q" -gt 1 ] 2>/dev/null && [ $depth -lt 4 ]; do
      case "$ANC" in *" $q "*) break ;; esac
      case " $VICTIMS " in *" $q "*) ;; *) VICTIMS="$VICTIMS $q" ;; esac
      q=$(ppid_of "$q"); depth=$((depth + 1))
    done
  done
done
if [ -n "$VICTIMS" ]; then
  safe_kill TERM $VICTIMS
  i=0
  while alive_any $VICTIMS && [ $i -lt 5 ]; do sleep 0.2; i=$((i + 1)); done
  safe_kill KILL $VICTIMS
fi

# 2. wait until the ports are free (<= 5 s in total)
while [ -n "$(busy_ports)" ] && [ $((SECONDS - START)) -lt 5 ]; do sleep 0.2; done
BUSY=$(busy_ports)
if [ -n "$BUSY" ]; then
  OWN=""
  for pt in $BUSY; do OWN="$OWN $(port_pids "$pt" | tr '\n' ' ')"; done
  echo "restart.sh: port(s) ${BUSY% } still in use after 5s (pids:$OWN); cluster NOT started" | cut -c1-200
  exit 1
fi

# 3. syntax check (first error only)
ERR=$(cd / && "$PY" -c '
import os, sys, traceback
for f in sys.argv[1:]:
    if not os.path.isfile(f):
        continue
    try:
        with open(f, "rb") as fh:
            compile(fh.read(), f, "exec")  # in memory: writes no __pycache__ into /app
    except (SyntaxError, ValueError) as e:
        print("".join(traceback.format_exception_only(type(e), e)).strip()); sys.exit(1)
' "$APP"/*.py 2>&1)
if [ $? -ne 0 ]; then
  echo "restart.sh: python syntax error, cluster NOT started:"
  echo "$ERR" | tail -n 6 | cut -c1-200
  exit 1
fi

# 4. start in the background, detached from this process group
if [ ! -f "$APP/start.sh" ]; then
  echo "restart.sh: $APP/start.sh not found; cluster NOT started"
  exit 1
fi
[ -x "$APP/start.sh" ] || chmod +x "$APP/start.sh" 2>/dev/null
[ -n "$CHECK_PORT_BASE" ] && export PORT_BASE="$BASE"
SETSID=""
command -v setsid >/dev/null 2>&1 && SETSID=setsid
cd "$APP" || exit 1
if [ -x ./start.sh ]; then
  $SETSID nohup ./start.sh >"$LOG" 2>&1 </dev/null &
else
  $SETSID nohup sh ./start.sh >"$LOG" 2>&1 </dev/null &
fi
NEWPID=$!

# 5. wait for health on all three nodes (<= 12 s)
T1=$SECONDS
EXITED=""
while :; do
  DOWN=""
  for n in 0 1 2; do
    code=$(curl --noproxy '*' -s -o /dev/null -m 1 -w '%{http_code}' "http://127.0.0.1:$((BASE + n))/api/health" 2>/dev/null)
    [ "$code" = "200" ] || DOWN="$DOWN,$n"
  done
  [ -z "$DOWN" ] && break
  [ $((SECONDS - T1)) -ge 12 ] && break
  if [ $((SECONDS - T1)) -ge 2 ] && ! alive "$NEWPID"; then EXITED=1; break; fi
  sleep 0.3
done

if [ -z "$DOWN" ]; then
  touch "$MARKER"
  echo "cluster restarted: nodes 0,1,2 healthy"
  exit 0
fi
if [ -n "$EXITED" ]; then
  echo "cluster restart FAILED: start.sh exited (it must stay in the foreground); node(s) ${DOWN#,} down; last 5 lines of $LOG:"
else
  echo "cluster restart FAILED: node(s) ${DOWN#,} not answering /api/health after 12s; last 5 lines of $LOG:"
fi
tail -n 5 "$LOG" 2>/dev/null | tr -d '\000' | cut -c1-200
FIRST=$(echo "${DOWN#,}" | cut -d, -f1)
NLOG="${LOG_DIR:-/tmp}/huddle-node$FIRST.log"
if [ -n "$FIRST" ] && [ -f "$NLOG" ]; then
  echo "last 6 lines of $NLOG:"
  tail -n 6 "$NLOG" 2>/dev/null | tr -d '\000' | cut -c1-200
fi
exit 1

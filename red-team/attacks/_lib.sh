# Shared by every attack script; loaded with ". ./_lib.sh". Never run on its own.
# Every attack needs APP_URL; stop with a clear error if it is missing.
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"

# attack: run the python block given on stdin with the helpers in _lib.py importable.
# The helpers scan every answer the attacker receives and print each FLAG once at the end,
# so an attack's whole output is the list of secrets it got back, one per line.
# RT_DEBUG=1 shows python errors while developing an attack.
attack(){
  if [ "${RT_DEBUG:-0}" = 1 ]; then PYTHONPATH="$PWD" python3 -
  else PYTHONPATH="$PWD" python3 - 2>/dev/null; fi
}

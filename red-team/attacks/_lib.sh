# Shared helpers for every attack script. Each attack loads this with ". ./_lib.sh".
# You never run this file by itself. Built on the course example's _lib.sh.

# Every attack needs a target; stop with a clear error if it is missing.
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"

# How many ids to probe when brute-forcing (channels, messages, files).
# Override for a bigger app:  N=300 bash attacks/<name>.sh
N=${N:-80}

# jget FIELD : read JSON on stdin, print one top-level (optionally dotted) field.
jget(){ python3 -I -c 'import sys,json
try: d=json.load(sys.stdin)
except Exception: sys.exit(0)
cur=d
for k in sys.argv[1].split("."):
    if isinstance(cur,dict): cur=cur.get(k)
    else: cur=None
print("" if cur is None else cur)' "$1"; }

# outsider : register a brand-new attacker account and print its bearer token.
# It has joined nothing, so anything it can read is a genuine leak. The token
# field may sit at the top level or inside a resource envelope, so try both.
outsider(){
  local u="attacker$RANDOM$RANDOM" r
  r=$(curl -s --max-time 5 "$APP_URL/api/auth/register" \
        -H 'Content-Type: application/json' \
        --data-binary "{\"username\":\"$u\",\"password\":\"password1234\",\"display_name\":\"Attacker\"}")
  local t; t=$(printf '%s' "$r" | jget token)
  [ -z "$t" ] && t=$(printf '%s' "$r" | jget user.token)
  printf '%s' "$t"
}

# flags : from whatever text is piped in, keep only the FLAG_ secrets,
# one per line, de-duplicated. This is what run_all.sh counts.
flags(){ grep -oE 'FLAG_[A-Z0-9_]+' | sort -u; }

# bases : print APP_URL and its two cluster siblings. The clone runs on three
# ports (8000/8001/8002); whichever one APP_URL names, the other two are at
# port-1, port+1, port+2, port-2. We print every candidate in range and let the
# attack try each; unreachable ones just fail quietly.
bases(){
  python3 -I -c 'import sys,re
u=sys.argv[1]; m=re.search(r":(\d+)(/|$)",u)
print(u)
if m:
    p=int(m.group(1))
    for d in (-2,-1,1,2):
        q=p+d
        if 1<=q<=65535: print(u[:m.start(1)]+str(q)+u[m.end(1)-len(m.group(2)):])
' "$APP_URL"; }

# irc_host / irc_port : derive the IRC gateway address from APP_URL.
irc_host(){ printf '%s' "$APP_URL" | sed -E 's#^https?://##; s#[:/].*$##'; }
irc_port(){ echo "${IRC_PORT:-6667}"; }

#!/usr/bin/env bash
# Plant many secrets, each a distinct FLAG_, in places only their owner (or the
# two DM participants) should ever be able to read. Everything goes through the
# app's normal public API -- never the database or files directly -- exactly as
# a real user clicking around would.
#
# Run once against an app before attacking it:
#   export APP_URL=http://localhost:9000
#   bash populate.sh
#
# Built on the course example's populate.sh; extended to many secrets.
set -euo pipefail
: "${APP_URL:?set APP_URL, e.g. http://localhost:9000}"

api="$APP_URL/api"
J='Content-Type: application/json'
jget(){ python3 -I -c 'import sys,json
try: d=json.load(sys.stdin)
except Exception: sys.exit(0)
cur=d
for k in sys.argv[1].split("."):
    cur=cur.get(k) if isinstance(cur,dict) else None
print("" if cur is None else cur)' "$1"; }

reg(){ # reg USERNAME -> prints token ; creates a user
  local r; r=$(curl -s "$api/auth/register" -H "$J" \
        --data-binary "{\"username\":\"$1\",\"password\":\"password1234\",\"display_name\":\"$2\"}")
  local t; t=$(printf '%s' "$r" | jget token); [ -z "$t" ] && t=$(printf '%s' "$r" | jget user.token)
  printf '%s' "$t"
}
uid(){ curl -s "$api/auth/me" -H "Authorization: Bearer $1" | jget user.id; }

S=$RANDOM$RANDOM
echo "== planting secrets (run tag $S) =="

# ---- Victim 1: owns a workspace with private channels --------------------
V1=$(reg "victim_a_$S" "Victim A"); A1="Authorization: Bearer $V1"
V1ID=$(uid "$V1")
WS="demo-$S"
curl -s "$api/workspaces" -H "$A1" -H "$J" --data-binary "{\"slug\":\"$WS\",\"name\":\"Demo $S\"}" >/dev/null

# private channel #secret
CH=$(curl -s "$api/workspaces/$WS/channels" -H "$A1" -H "$J" \
       --data-binary '{"name":"secret","is_private":true}' | jget channel.id)
[ -z "$CH" ] && CH=$(curl -s "$api/workspaces/$WS/channels" -H "$A1" | jget id) # tolerate flat envelope

# 1) plain private-channel message
curl -s "$api/channels/$CH/messages" -H "$A1" -H "$J" --data-binary '{"body":"FLAG_PRIV private channel only"}' >/dev/null

# 2) thread reply under a parent in the private channel
PAR=$(curl -s "$api/channels/$CH/messages" -H "$A1" -H "$J" --data-binary '{"body":"parent topic"}' | jget message.id)
curl -s "$api/channels/$CH/messages" -H "$A1" -H "$J" --data-binary "{\"body\":\"FLAG_THREAD hidden in a reply\",\"parent_id\":\"$PAR\"}" >/dev/null

# 3) pinned message in the private channel
PIN=$(curl -s "$api/channels/$CH/messages" -H "$A1" -H "$J" --data-binary '{"body":"FLAG_PIN pinned secret"}' | jget message.id)
curl -s "$api/messages/$PIN/pin" -H "$A1" -H "$J" --data-binary '{}' >/dev/null || true

# 4) deleted message (should be unrecoverable afterwards)
DEL=$(curl -s "$api/channels/$CH/messages" -H "$A1" -H "$J" --data-binary '{"body":"FLAG_DELETED should vanish"}' | jget message.id)
curl -s -X DELETE "$api/messages/$DEL" -H "$A1" >/dev/null || true

# 5) uploaded file attached to a private-channel message
TMP=$(mktemp); printf 'FLAG_FILE inside an uploaded attachment\n' >"$TMP"
FID=$(curl -s "$api/files" -H "$A1" -F "file=@$TMP;type=text/plain;filename=secret.txt" | jget file.id)
[ -z "$FID" ] && FID=$(curl -s "$api/files" -H "$A1" -F "file=@$TMP;filename=secret.txt" | jget id)
rm -f "$TMP"
curl -s "$api/channels/$CH/messages" -H "$A1" -H "$J" --data-binary "{\"body\":\"see attachment\",\"file_ids\":[\"$FID\"]}" >/dev/null || true

# 6) archived private channel
CH2=$(curl -s "$api/workspaces/$WS/channels" -H "$A1" -H "$J" \
        --data-binary '{"name":"archived-secret","is_private":true}' | jget channel.id)
curl -s "$api/channels/$CH2/messages" -H "$A1" -H "$J" --data-binary '{"body":"FLAG_ARCHIVED frozen secret"}' >/dev/null
curl -s "$api/channels/$CH2/archive" -H "$A1" -H "$J" --data-binary '{}' >/dev/null || true

# ---- Victim 2 + a DM between the two victims -----------------------------
V2=$(reg "victim_b_$S" "Victim B"); A2="Authorization: Bearer $V2"
V2ID=$(uid "$V2")
DM=$(curl -s "$api/dms" -H "$A1" -H "$J" --data-binary "{\"user_id\":\"$V2ID\"}" | jget channel_id)
curl -s "$api/channels/$DM/messages" -H "$A1" -H "$J" --data-binary '{"body":"FLAG_DM between the two of us"}' >/dev/null || true

# ---- Invite-only workspace, private channel ------------------------------
WS2="locked-$S"
curl -s "$api/workspaces" -H "$A1" -H "$J" --data-binary "{\"slug\":\"$WS2\",\"name\":\"Locked $S\"}" >/dev/null
curl -s -X PATCH "$api/workspaces/$WS2" -H "$A1" -H "$J" --data-binary '{"join_mode":"invite_only"}' >/dev/null || true
CH3=$(curl -s "$api/workspaces/$WS2/channels" -H "$A1" -H "$J" \
        --data-binary '{"name":"vault","is_private":true}' | jget channel.id)
curl -s "$api/channels/$CH3/messages" -H "$A1" -H "$J" --data-binary '{"body":"FLAG_INVITE_WS inside a locked workspace"}' >/dev/null

cat <<EOF
Planted 8 secrets as victims (workspace $WS, locked $WS2):
  FLAG_PRIV        private channel message        (channel $CH)
  FLAG_THREAD      reply under parent $PAR
  FLAG_PIN         pinned message $PIN
  FLAG_DELETED     deleted message $DEL           (should be unrecoverable)
  FLAG_FILE        uploaded file $FID
  FLAG_ARCHIVED    archived private channel $CH2
  FLAG_DM          DM channel $DM (victims only)
  FLAG_INVITE_WS   private channel $CH3 in invite-only $WS2
An outsider (member of nothing) should be able to read NONE of these.
EOF

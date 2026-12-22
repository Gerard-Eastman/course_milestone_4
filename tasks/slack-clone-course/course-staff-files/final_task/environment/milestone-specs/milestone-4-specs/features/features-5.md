# C.5: profiles and user.updated (C30-C33)

Start only when check_features_4.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply here; check_features_5 re-tests them.

**Uses** (call these, never rewrite them): core.py tx(), fail(), parse_body(), user_obj(), user_by_id(); server.py tail_loop(), ws_handler().

**Adds**:
- `api_auth.py`: get_user() for GET /api/users/{id} (route `{id:[0-9]+}`), if it is not there yet.
- `api_features.py`: patch_me() for PATCH /api/users/me.
- core.py: emit_global(c, frame): inside the caller's `tx()`, insert an `events` row with channel_id 0, event_id = (largest event_id of channel 0) + 1, kind = the frame's type, payload = the frame JSON; mark the transaction as emitting (wakes the tailer like emit()).
- server.py: a set ALL of every open socket of this node (add after the handshake, discard in the `finally`); tail_loop(): a row with channel_id 0 is sent to every socket in ALL (no subscription or last-sent check), other rows as before.

| Method and path | OK | Body keys |
| --- | --- | --- |
| GET /api/users/{id} | 200 | user |
| PATCH /api/users/me `{display_name?, timezone?, avatar_url?, status_text?, status_emoji?}` | 200 | user |

## Profiles

- **C30** GET /api/users/{id} -> 200 `{user}` (UserObj, R10) of any user, for any logged-in caller, on every node. Unknown id -> 404.
- **C31** PATCH /api/users/me changes only the keys sent (any subset, `{}` too) and returns 200 `{user}` (the caller after the change). Changes persist: GET /api/users/{id}, GET /api/auth/me and the `author` of the user's messages show them on every node. Other keys (username, id, unknown ones) are ignored.
- **C32** Validation, all before any change; any failure -> 400 and nothing changes: every sent field must be a string (null -> 400). display_name 1-80 chars with a non-space character; status_text 0-100 chars; status_emoji 0-64 chars; avatar_url 0-500 chars; timezone a name that Python `zoneinfo.ZoneInfo(name)` accepts (raises nothing; catch every exception), 1-64 chars: `UTC`, `America/New_York`, `Asia/Tokyo` are valid, `Mars/Olympus`, `""`, `+05:00` are not.
- **C33** Every 200 PATCH (also `{}`) calls emit_global() with exactly `{"type": "user.updated", "user": <UserObj after the change>}`: no channel_id, no event_id. Every open WebSocket on all 3 nodes (any user, subscribed to anything or nothing) receives it once. It never appears in a resume replay and no channel's event_id or head_event_id changes. A 400 sends nothing.

Check: bash /spec/features/checks/check_features_5.sh

Next step, after this check shows 0 failed: S.1 access rules for files, leave, deleted text, WebSocket, `cat /spec/security/security-1.md`. Do not skip it, whatever a harness message lists.

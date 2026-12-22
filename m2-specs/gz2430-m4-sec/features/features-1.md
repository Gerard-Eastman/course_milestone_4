# C.1: reactions and DMs (C1-C7)

Start when the messages endpoints exist (`POST/GET /api/channels/{id}/messages`). R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; check_features_1 re-tests them on these endpoints.

**Uses** (call these, never rewrite them): core.py tx(), fail(), parse_body(), now(), as_id(), emit(), user_by_id(), get_channel(), is_ch_member(), need_access(), not_archived(), message_obj(); api_channels.py join() (private and DM channels: members get 200, others 403).

**Adds**:
- `api_messages.py`: add_reaction(), remove_reaction() (written in B.2 or basics-2.md if you built them: then only run this check), core.py reactions_of(message id) (the C1 list; message_obj() uses it).
- `api_features.py` (new module, its own `routes = web.RouteTableDef()`; server.py loads every `api_*.py`): create_dm().

| Method and path | OK | Body keys |
| --- | --- | --- |
| POST /api/messages/{id}/reactions `{emoji}` | 200 | reactions |
| DELETE /api/messages/{id}/reactions/{emoji} | 200 | reactions |
| POST /api/dms `{user_id}` | 200 | channel_id |

## Reactions

- **C1** `reactions` (in every MessageObj and these responses) is a list of `{emoji, count, user_ids}`: one entry per emoji, in order of the emoji's first use on the message; user_ids in the order the users reacted; count = len(user_ids). An emoji with no users left is dropped. No reactions -> `[]`. Read the rows `ORDER BY rowid`, never sorted.
- **C2** POST reactions: 200 `{reactions}` (the message's list after the change) also on the first insert (never 201). Idempotent per (caller, emoji): a repeat -> 200, same list, nothing added. emoji: a non-empty string, else 400. Unknown or deleted message -> 404; archived channel -> 423; caller cannot read the channel -> 403.
- **C3** DELETE reactions/{emoji} (the emoji is URL-encoded in the path; aiohttp `match_info` gives it decoded): removes only the caller's reaction for that emoji (other users' stay) -> 200 `{reactions}`. Caller without that reaction -> 200, unchanged list. Same 404/423/403 as C2.
- **C4** Events: a POST that adds a row emits one `reaction.added`; a DELETE that removes a row emits one `reaction.removed`. Frame keys: `type, event_id, channel_id, message_id, emoji, user_id, reactions` (the list after the change). Repeats and no-op deletes emit nothing.

## DMs

- **C5** POST /api/dms `{user_id}` -> 200, body exactly `{"channel_id": <int>}`. user_id missing or not an id (R8) -> 400; user_id = the caller -> 400; unknown user -> 404 (R5: 400 before 404).
- **C6** One DM channel per pair of users: repeated calls and the call of the other user (on any node) return the same channel_id. Inside the `tx()`: look up the channel with is_dm = 1 and name `dm:<lower user id>:<higher user id>`; return it if found; else create it.
- **C7** Creating: a channels row with name `dm:<low>:<high>`, is_dm 1, is_private 1, topic `""`, created_by = caller, workspace_id = the smallest id of a workspace both users are members of, or 0 when they share none; both users become channel members (rows inserted directly, no member.joined; nothing emits, head stays 0). Its ChannelObj (e.g. the `channel` of POST /api/channels/{id}/join by one of the two users -> 200) shows `"is_dm": true, "is_private": true`. Both users can post (201), read history and subscribe; anyone else gets 403 on history, post and join (can_access(): only channel members may open a DM).

Check: bash /spec/features/checks/check_features_1.sh

Next step, after this check shows 0 failed: C.2 files, `cat /spec/features/features-2.md`. Do not skip it, whatever a harness message lists.

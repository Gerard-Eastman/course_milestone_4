# C.4: user groups, @group / @here / @channel mentions, mention_count (C21-C29)

Start only when check_features_3.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply here; check_features_4 re-tests them.

**Uses** (call these, never rewrite them): core.py tx(), fail(), parse_body(), as_id(), get_ws(), role_of(), store_mentions(), read_state(); api_messages.py post_message(), edit_message() (both store resolve_mentions() of the body).

**Adds**:
- schema.sql: tables `groups` (id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id, handle, name, created_by, created_at, UNIQUE(workspace_id, handle)), `group_members` (group_id, user_id, PRIMARY KEY both), `presence` (conn_id TEXT PRIMARY KEY, user_id, node_id). Then `rm -f /app/data/huddle.db*` in the same command.
- `api_features.py`: group_obj(row), list_groups(), create_group(), patch_group(), delete_group().
- core.py: resolve_mentions(body, channel row, author id) rewritten as C26-C28.
- server.py ws_handler(): presence rows (C27).

| Method and path | OK | Body keys |
| --- | --- | --- |
| GET /api/workspaces/{slug}/groups | 200 | groups |
| POST /api/workspaces/{slug}/groups `{handle, name?, user_ids?}` | 201 | group |
| PATCH /api/workspaces/{slug}/groups/{handle} `{name?, user_ids?}` | 200 | group |
| DELETE /api/workspaces/{slug}/groups/{handle} | 200 | exactly `{"deleted": true}` |

## Groups

- **C21** GroupObj has exactly 4 keys: `id` (int), `handle`, `name`, `member_user_ids` (int user ids, in the order of the user_ids that set them, each once). Requests send `user_ids`; responses never have a `user_ids` or `members` key.
- **C22** GET groups: the workspace's groups, id order (`[]` when none). Unknown slug -> 404; caller not a member of the workspace (any role counts) -> 403.
- **C23** POST groups: any workspace member (guests too), else 403; unknown slug -> 404. handle: a string matching `^[a-z0-9][a-z0-9_-]{0,31}$` and not `channel` or `here`, else 400. name: absent or null -> the handle; else a string with a non-space character, at most 80 chars, else 400. user_ids: absent or null -> `[]`; else a list of ids (R8) of members of this workspace, else 400; a repeated id is allowed: keep its first position. Duplicate handle in the workspace -> 409 (R5: after the 400 checks). created_by = caller.
- **C24** PATCH: unknown slug or handle -> 404; caller is not the group's creator and not the workspace owner -> 403 (admins too); name and user_ids as in C23 (400); omitted keys stay; user_ids replaces the whole member list. Other keys (handle too) are ignored.
- **C25** DELETE: unknown slug -> 404; group exists and the caller is not its creator or the workspace owner -> 403; else delete the group and its members. An unknown or already deleted handle -> the same 200 `{"deleted": true}`. The handle can then be created again (201).

## Mentions (applies to every post and edit; mentions are stored at that moment)

- **C26** Tokens = the captures of the Python regex `(?<![\w@])@([A-Za-z0-9_-]+)(?![\w@])` on body, in body order. For each token, the first match wins: (a) the whole token is the handle of a group of the channel's workspace -> the group's members who are members of this channel now (one who has not joined it gets no mention from this token); (b) name = the token up to its first `-` (all of it when it has none); name `channel` -> every channel member; (c) name `here` -> the channel members with an open WebSocket (C27); (d) else the user with username = name, if that user is a member of the channel's workspace (any role); unknown names and an empty name give nothing. So `@bob,` and `@bob-x` mention bob, `@here!` is @here, `foo@bob` and `@bob@x.com` mention nobody.
- **C27** Presence: in ws_handler(), after the token check and BEFORE the handshake answer (aiohttp `prepare`), insert a `presence` row (conn_id unique per socket, e.g. node id + ":" + a counter; user_id; node_id); delete it when the socket closes (in the same `finally` that ends the socket; also when the handshake fails). At node start (before serving) delete the rows with this node's node_id. `@here` = channel members having at least one presence row (a socket on any node, subscribed or not).
- **C28** mentions = the ids from all tokens and all forms merged: never the author, each id once, in order of first appearance. A group adds its users in member_user_ids order; @here and @channel add theirs in the order they joined the channel.
- **C29** mention_count (read state) counts messages whose stored mentions include the caller: `@bob @grp @channel` gives bob +1, not +3. A user's own messages never raise their own mention_count, whatever they mention.

Check: bash /spec/features/checks/check_features_4.sh

Next step, after this check shows 0 failed: C.5 profiles, user.updated, `cat /spec/features/features-5.md`. Do not skip it, whatever a harness message lists.

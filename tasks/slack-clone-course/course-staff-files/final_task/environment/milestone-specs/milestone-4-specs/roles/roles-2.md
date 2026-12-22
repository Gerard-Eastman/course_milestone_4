# A.2: workspaces, members, role change, join, channel create

Start only when check_roles_1.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; they are not repeated.

**Uses** (call these, never rewrite them): core.py tx(), fail(), parse_body(), now(), as_id(), emit(); A.1 user_obj(), user_by_id().

**Adds**:
- `api_workspaces.py`: create_workspace(), list_workspaces(), list_members(), patch_workspace(), patch_member() (success paths; their error orders come in A.3).
- `api_channels.py`: create_channel() (A29; until B.1 store name, is_private (omitted = false) and topic (omitted = "") as sent), join(), add_channel_member() (inserts a channel membership; only when it inserted one, emits member.joined with `user_id` and `user`, A18 step 7).
- core.py: ws_obj(), channel_obj() (ChannelObj, R11), member_obj(), role_of(), get_ws() (unknown slug -> 404), get_channel() (unknown id -> 404), is_ch_member().

| Method and path | OK | Body keys |
| --- | --- | --- |
| POST /api/workspaces | 201 | workspace, general_channel |
| GET /api/workspaces | 200 | workspaces |
| PATCH /api/workspaces/{slug} | 200 | workspace |
| GET /api/workspaces/{slug}/members | 200 | members |
| PATCH /api/workspaces/{slug}/members/{user_id} | 200 | member |
| POST /api/workspaces/{slug}/channels `{name, is_private?, topic?}` | 201 | channel |
| POST /api/channels/{id}/join | 200 | channel |

- WorkspaceObj `{id, slug, name, owner_id, join_mode}`: id and owner_id (current owner) are ints; join_mode is "open" or "invite_only".
- Member entry (each `members` item, every `member`): `{user_id, role, username, display_name, user}`. user is the full UserObj; user_id (int), username, display_name copy it. role: "owner", "admin", "member" or "guest".
- "owner/admin" means the caller's role in this workspace is owner or admin (A28).

## Workspaces

- **A6** Every `workspace` and `workspaces` item is a WorkspaceObj. Create takes an optional join_mode "open" (default, also for null) or "invite_only"; other values: 400.
- **A7** Create body `{slug, name, join_mode?}`, any user. One transaction: the workspace (slug, name as sent, owner_id = caller); the caller's members row with role owner; public channel "general" (topic "", is_private false, is_archived false), returned as general_channel; the caller in its channel members. Members is then exactly the caller as owner.
- **A8** slug must fully match `^[a-z0-9-]{2,32}$` as sent (no lowercasing or trimming; any hyphen placement is fine), else 400 (uppercase, underscore, space, non-string). name: a string with a non-whitespace char, else 400.
- **A9** Existing slug: 409 for any user on any node; the workspace is unchanged and the caller gets no membership.
- **A10** List: every workspace where the caller has any role (guest too), each once, by id ascending; `[]` for a new user; not paginated (no next_cursor).
- **A11** Members: one entry per member, not paginated; exactly one owner at all times, whose user_id = owner_id. Any member (guest too): 200; non-member: 403; unknown slug: 404.

## Joining channels

- **A13** Join takes no body. Owner, admin or member on a public channel: 200 with that channel; the caller becomes a channel member. Joining again (e.g. the creator on #general): 200, same body.
- **A14** Open workspace, non-member on a public channel: 200; the same transaction adds them to the workspace as "member" and to that channel only (not #general).

## Settings, roles, channel create

- **A19** PATCH workspace by owner/admin with any subset of {name, join_mode} applies every given field; `{}` changes nothing. id, slug and owner_id never change; other keys are ignored. Admins may set join_mode too.
- **A21** Role PATCH body `{role}`: "admin", "member" or "guest". The owner may set any non-owner member to any of the three. An admin may set any member or guest to any of the three (admin too) and may change their own role. Returns the target's entry with the new role; the same role again: 200.
- **A29** Channel create (`POST /api/workspaces/{slug}/channels`; fields and validation: B1-B4): guest 403 (public and private); member 201 if is_private is omitted or false, 403 if true; owner/admin 201 for both. A successful create returns 201 `{channel}` (a ChannelObj, R11) and makes the creator a member of the new channel in the same transaction. A rejected create stores nothing (the name stays free). A guest set back to member can create public channels.

Check: bash /spec/roles/checks/check_roles_2.sh

Next step, after this check shows 0 failed: A.3 join and error orders, `cat /spec/roles/roles-3.md`. Do not skip it, whatever a harness message lists.

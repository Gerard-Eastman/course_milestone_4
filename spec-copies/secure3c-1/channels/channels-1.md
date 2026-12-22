# B.1: channels, workspace detail, access, archive (B1-B14)

Start only when check_roles_4.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; check_channels_1 re-tests them on these endpoints.

**Uses** (call these, never rewrite them): A.2 create_channel(), join(), add_channel_member(), role_of(), is_ch_member(), ws_obj(), channel_obj(), get_ws(), get_channel(); A.3 not_archived().

**Adds**:
- create_channel() gets the B2-B4 checks.
- `api_workspaces.py`: workspace_detail() (`read_state` is `[]` until B.3, B56).
- `api_channels.py`: patch_channel(), leave(), channel_members(), archive(), unarchive(). Until B.4 (B44) they need not emit events; join keeps emitting member.joined.
- core.py: can_access() (B9), need_access() (403 when can_access() is false).

## Endpoints (200 unless noted; exactly these top-level keys)

- POST /api/workspaces/{slug}/channels `{name, is_private?, topic?}` (who may create, status, body: A29)
- GET /api/workspaces/{slug} -> `{workspace, channels, read_state}`
- PATCH /api/channels/{id} `{topic}`; POST /api/channels/{id}/leave, /archive, /unarchive -> `{channel}`
- GET /api/channels/{id}/members -> `{members}`

## Channels

- **B1** Create: channel = the given name, is_private and topic (defaults: B3), is_archived false, workspace_id = the workspace's
  id. Unknown keys such as `description` are ignored (never fill topic).
- **B2** name: a string fully matching `^[a-z0-9-]{1,32}$` as sent, stored as sent; never trim or lowercase. Else 400 ("",
  "Bad Name", "UPPER", "under_score", " eng ", 33 chars).
- **B3** topic: a string of at most 250 characters (Python len), stored exactly as sent. Create: omitted or null -> ""; non-string
  or 251 chars -> 400, nothing created. is_private must be true, false, null or omitted (= false), else 400. PATCH: "" clears;
  null, non-string or 251 chars -> 400, topic unchanged.
- **B4** Name already used in the workspace -> 409: archived, private and "general" included. Another workspace -> 201.
- **B5** Detail: workspace = WorkspaceObj (A6); channels = ChannelObj list by id ascending (#general first), no duplicates: every
  non-archived public channel (joined or not) and the non-archived private channels the caller is in; never DMs. read_state: B56.
- **B6** `?include_private=1` or `=true` (any case) by the workspace owner or an admin also lists private channels they are not
  in. Anyone else, any other value: omitted.
- **B7** Archived channels are omitted unless `?include_archived=` is `1` or `true` (any case); then listed with is_archived true.
  `0`, `false`, `yes`, absent: omitted. B5/B6 still apply.
- **B8** Unknown slug -> 404. Authenticated non-member: open workspace -> 200, public channels only (include_private ignored),
  read_state for the caller, and they do not become a member; invite_only workspace -> 403.
- **B9** can_access(user, channel) = channel member, OR the channel is public (not private, not DM) and the user's workspace role
  is owner, admin or member. 403 when false on: GET messages, members, pins, read; POST read; POST messages (and replies); GET
  replies; pin; unpin; reactions. Posting never adds the poster to the channel.
- **B10** PATCH channel: a channel member, or the workspace's current owner even when not a member (public or private). Anyone
  else (admins too) -> 403, topic unchanged. Only topic changes: name, is_private, is_archived are ignored; `{}` -> 200, no
  change.
- **B11** Leave removes the caller. Not a member (never joined, already left) -> same 200, no change. Allowed on #general and on
  archived channels.
- **S2** (access rule; it wins over B11 where they differ) can_reach(channel, user), in core.py, is true when can_access() (B9)
  is true, OR the channel is public (not private, not a DM), its workspace's join_mode is `open` and the user has no role in
  that workspace. So it is false for: a non-member of a private channel or DM; a user with no role in an `invite_only`
  workspace (its public channels too); a guest of the workspace who is not a member of the channel. POST leave by a caller for
  whom can_reach() is false -> 404 with the same JSON body as for an unknown channel id, never the channel (its name and topic
  stay hidden); nothing changes, nothing is emitted. Check it right after the 404 for an unknown id, before anything is
  deleted. Read roles and join_mode from the database on every request (no caches).
- **B12** members = exactly the current channel members as UserObj (creator and joiners, not leavers); not paginated.
- **B13** archive / unarchive: only the workspace's current owner (no channel membership needed; private channels and #general
  too); is_archived becomes true / false. Anyone else (admins, the channel's creator) -> 403; after transfer_ownership the
  previous owner gets 403 and the new owner 200. A repeat -> 200, unchanged (never 409/423).
- **B14** While archived, these return 423 for every caller and change nothing: POST messages (and replies), PATCH channel, join,
  pin, unpin, PATCH and DELETE message, POST and DELETE reactions (message routes use the message's channel). Still working: every
  GET (search too), POST read, leave, archive, unarchive. 423 comes before 403 (R5): an outsider's write -> 423 (private too).

Check: bash /spec/channels/checks/check_channels_1.sh

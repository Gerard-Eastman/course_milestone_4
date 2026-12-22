# B.3: search, pins, mentions, read state

Start only when check_channels_2.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; check_channels_3 re-tests them on these endpoints.

**Uses** (call these, never rewrite them): A.2 add_channel_member(), is_ch_member(); A.3 not_archived(); B.1 workspace_detail(), can_access(), need_access(); B.2 post_message(), edit_message(), message_obj(), enc_cursor(), dec_cursor().

**Adds**:
- `api_messages.py`: search(), pin(), unpin(), list_pins(); post_message() handles `/invite` (B57, optional, do last).
- `api_channels.py`: get_read(), post_read().
- core.py: resolve_mentions() (post_message() and edit_message() store mentions; message_obj() reads them), read_state() (workspace_detail() fills `read_state` with it, B56).

## Endpoints (200 unless noted; exactly these top-level keys)

- Lists, each plus `next_cursor`: GET /api/search?q= `{results}`, GET /api/channels/{id}/pins `{pins}`
- POST /api/messages/{id}/pin (no body) -> `{pin}`; DELETE /api/messages/{id}/pin -> exactly `{"unpinned": true}`
- GET /api/channels/{id}/read; POST it `{last_read_event_id}` -> `{read_state}`

## Search

- **B28** results = plain MessageObj items (no wrapper) whose body contains q (trimmed) case-insensitively; `%` and `_` match
  literally (LIKE ... ESCAPE). Replies included, newest first by id. q missing, empty or blank -> 400.
- **B29** Only channels the caller can_access (B9). `workspace_id=<int>` limits to that workspace; unknown or not the caller's ->
  exactly `{"results": [], "next_cursor": null}`; non-integer -> 400.

## Pins

- **B30** pin = `{message_id, pinned_by (user id), pinned_at}`. Pinning a pinned message (anyone) -> 200, the identical original
  pin object; still one list entry.
- **B31** Unpin of a message that is not pinned -> the same 200 body.
- **B32** Items: `{message (current MessageObj), pinned_by, pinned_at, message_id}`, newest pin first (pins.id DESC; unpin deletes
  the row). A repeated pin does not move an item; unpin then pin moves it to the top. None -> exactly
  `{"pins": [], "next_cursor": null}`.

## Mentions

- **B33** Tokens = captures of the Python regex `(?<![\w@])@([A-Za-z0-9_]+)(?![\w@])` on body (not blocks). Match: "@bob,",
  "(@bob)", "@bob's", "x\n@bob". No match: "foo@bob", "carol@bob.com", "@bob@example.com". Exact, case-sensitive username lookup
  ("@bobzz", "@BOB" are not bob). Unknown names are skipped.
- **B34** mentions = ids of matched users who are members (any role, guests too) of the channel's workspace; channel membership
  not needed. Stored at post time (a later join does not change old messages); replies alike; PATCH message recomputes them.
- **B35** Never the author; each id once; in order of first appearance in body, not sorted ("@C @B" -> [C, B]).
- **B36** Token exactly "channel" -> every current channel member except the author; deduped with other ids. "x@channel" matches
  nothing; "@channels" and "@Channel" are plain username lookups.

## Read state

- **B51** read_state = exactly `{channel_id, last_read_event_id, unread_count, mention_count}`, ints >= 0. Never POSTed ->
  last_read_event_id 0 (joining does not move it); a fresh channel -> `{C, 0, 0, 0}`.
- **B52** unread_count = non-deleted messages of the channel (top-level and replies, any author, the caller too) with event_id >
  last_read_event_id. Joins, reactions, edits, topic changes never count. A join still takes an event_id: add_channel_member() must already emit member.joined (A18 step 7). So after X joins a fresh channel, X's three posts are events 2, 3, 4, and POST read 3 leaves 1 unread.
- **B53** mention_count = those messages whose stored mentions include the caller (each message once; @channel counts).
- **B54** POST read N: last_read_event_id = max(old, N), counts recomputed. N <= old (0 too) -> 200, unchanged (never 400/409). N
  > head is stored as given (no clamp). Per (user, channel).
- **B55** last_read_event_id must be an int >= 0: missing, null, "5", "abc", 1.5, true, -1 or no body -> 400. 0 -> 200.
- **B56** Detail read_state is a JSON list (never a map): one entry per item of `channels`, same order (archived ones when listed,
  channels the caller cannot open too), each = read_state() for the caller at that moment (what GET read returns when allowed).
- **B57** (optional, do last) A top-level body of exactly `/invite @username` by a member of a private channel -> 201
  `{message: null, invited_user: UserObj, channel: ChannelObj}`; the user (a workspace member, else 400) becomes a channel member
  (member.joined) and can then join (200) and read.

Check: bash /spec/channels/checks/check_channels_3.sh

Next step, after this check shows 0 failed: B.4 WebSocket events, `cat /spec/channels/channels-4.md`. Do not skip it, whatever a harness message lists.

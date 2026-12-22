# B.4: WebSocket events

Start only when check_channels_3.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply here.

**Uses** (call these, never rewrite them): core.py emit(), head(), as_id(), is_int(), tx(); A.2 get_channel(), is_ch_member().

**Adds**:
- server.py: ws_handler() answers subscribe and resume frames; one `asyncio.Queue` and one writer task per socket; tail_loop() started with the app (foundation Fan-out).
- Every emit() call sends the B41 fields; leave(), patch_channel(), archive(), unarchive() emit as B44 says.

## WebSocket

- **B37** `ws://127.0.0.1:{8000,8001,8002}/api/ws?token=<token>` (M0-3) is served on the REST port. The server sends nothing until
  the client does; it answers pings and never closes an idle socket.
- **B38** Each message, both ways, is one text frame holding one JSON object; server frames have a string "type" (never arrays or
  batches). Reply `{"type":"error","error":"<text>"}`, plus channel_id (int) whenever the frame's channel_id is numeric, to:
  invalid JSON, unknown type, missing or non-numeric channel_id, unknown channel, a channel the user may not subscribe to (B40),
  non-int since_event_id. The socket stays open; nothing is subscribed. Send no types other than the 11 kinds, user.updated,
  subscribed, resumed, resume.gap, error.
- **B39** `{"type":"subscribe","channel_id":C}` -> within 1 s, before any event of C,
  `{"type":"subscribed","channel_id":C,"head_event_id":H}` (ints): H = event_id of C's latest durable event of any kind, 0 if none
  (same on every node). No replay: then each event of C with event_id > H arrives once, live, from any node's writes. A socket
  gets frames only of channels it subscribed to or resumed. A repeated subscribe answers subscribed with the current head but
  leaves the socket's last-sent event_id for C unchanged (set it to H only for a channel new to the socket): tail_loop() still sends the events after it; the subscribe handler itself never sends events.
- **B40** Any authenticated user may subscribe to or resume a public channel, even outside its workspace. A private channel needs
  channel membership, else an error frame and no events.
- **B41** Durable frame: top-level "type", "event_id" (int >= 1), "channel_id" (int) and the kind's payload keys at the same level
  (no data/payload wrapper). The 11 kinds:
  - message.created (top-level post), message.updated: `message` = MessageObj equal to the REST response's message.
  - message.reply: `message` (same) and `parent_id` (= message.parent_id).
  - message.deleted: `message_id`, `parent_id` (null for top-level), `message` = `{id, channel_id, parent_id}`.
  - reaction.added, reaction.removed: `message_id`, `emoji`, `user_id`, `reactions` (after the change, as in the REST response).
  - member.joined, member.left: `user_id`, `user` (UserObj, user.id == user_id).
  - channel.updated, channel.archived, channel.unarchived: `channel` = ChannelObj after the change.
- **B44** Joins emit as in A18 step 7 (onboarding joins too). A leave that removes the caller -> one member.left; a no-op leave ->
  nothing. Every successful PATCH channel -> one channel.updated (same topic too). archive / unarchive -> channel.archived /
  channel.unarchived only when the state changes.
- **B45** Nothing else in Specs A and B emits or advances the sequence: failed requests (any 4xx), no-op repeats, channel and workspace creation
  with the creator's memberships (fresh channels start at head 0), invitation create, accept, revoke, role changes, transfer,
  workspace PATCH, pin, unpin, POST read.
- **B46** event_id is per channel: 1, 2, 3, ... no gaps, shared by the 11 kinds and all nodes; never global, never the message id.
  Every node sends the stored frame JSON unchanged.
- **B47** Hundreds of concurrent posts to one channel from all nodes all return 201 (never 500 or "database is locked"); event_ids
  are exactly head+1..head+n; a subscriber on each node gets all in increasing order, identical on all nodes.
- **B48** A subscriber on any node gets a frame written on any node within 1 s; under B47 load the median is <= 300 ms, p95
  <= 800 ms, at most 1% missing.
- **B49** `{"type":"resume","channel_id":C,"since_event_id":k}` (int k): send C's stored frames k+1..head in order, identical to
  the live ones as committed (a later edit does not change them), then `{"type":"resumed","channel_id":C,"head_event_id":head}`.
  Any node; a fresh socket needs no subscribe. k >= head -> only resumed (real head). Then the socket is subscribed: live events
  go on at head+1 without gap or duplicate under concurrent writes (set the position = head and send resumed in one synchronous
  step).
- **B50** Keep at least the last 1000 events per channel; earliest = max(1, head - 999). If k+1 < earliest (any negative k), first
  send `{"type":"resume.gap","channel_id":C,"earliest_event_id":E}`, then events E..head, resumed, live events.

Check: bash /spec/channels/checks/check_channels_4.sh

Next step, after this check shows 0 failed: C.1 reactions, DMs, `cat /spec/features/features-1.md`. Do not skip it, whatever a harness message lists.

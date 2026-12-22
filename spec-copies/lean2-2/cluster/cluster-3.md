# D.3: delivery speed under concurrent writes

Start only when check_cluster_2.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply here.

**Uses** (call these, never rewrite them): core.py db(), tx(), emit(); server.py tail_loop() with WAKE (D.2), ws_handler() and its per-socket queue and writer task; api_messages.py post_message().

**Adds**: nothing new if D.1 and D.2 pass and these hold (fix the first one that is false when the check fails):
- core.py db(): `PRAGMA busy_timeout=10000` and sqlite3 `timeout=10` on the one connection per process; every write in tx() with `BEGIN IMMEDIATE`; never `await` inside tx().
- tail_loop(): one query per pass for the rows with seq > its position (up to 1000 rows, in seq order); for each row it puts the stored payload text, unchanged, on the queue of each local subscribed socket. No database query and no JSON encoding per socket, no `await` per socket.
- Each socket's writer task is the only code that awaits the send, so a slow client never delays the tailer or other sockets.
- No handler sleeps; no handler waits on another node or on Redis.

## Rules

- **D12** Under concurrent writes from all three nodes (the check: 6 writers, 2 per node, 300 posts in total, alternating between 2 channels of one workspace, all at once), every `POST /api/channels/{id}/messages` returns 201 (never 500 or "database is locked"). Each channel's event_ids are exactly 1..n with no gap and no duplicate, and every subscriber socket (the check: 3 per node, each subscribed to both channels) receives every message.created frame of both channels, each channel in increasing event_id order.
- **D13** Per subscriber socket, the message.created delivery latency (from the moment the client sends the POST until the frame arrives on that socket, on any node) has median <= 300 ms and p95 <= 800 ms, and at most 1% of the expected frames are missing.

The check is the whole of component D: its first parts repeat D.1 and D.2.

Check: bash /spec/cluster/checks/check_cluster_3.sh

Next step, after this check shows 0 failed: E.1 message edit and delete, `cat /spec/clients/clients-1.md`. Do not skip it, whatever a harness message lists.

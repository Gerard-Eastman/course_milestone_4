# D.2: Redis wake-up notifier and a killed Redis

Start only when check_cluster_1.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply here.

Redis is only a wake-up signal, never the source of truth: events live in the `events` table, every node still reads it every 0.1 s, and a dead Redis only removes the shortcut. No Redis package: raw RESP over an asyncio socket (requirements.txt stays exactly `aiohttp>=3.9,<4`).

**Uses** (call these, never rewrite them): core.py tx(), emit(); server.py tail_loop(), on_startup hook, main(); supervisor.py main() and spawn() from D.1.

**Adds**:
- core.py: module list `ON_COMMIT = []`. emit() sets a module flag; tx() clears it at BEGIN and, after a successful COMMIT, calls every function in ON_COMMIT (no arguments) when the flag is set. Nothing is called after a ROLLBACK.
- server.py: module `WAKE = asyncio.Event()`. tail_loop(): instead of sleeping 0.1 s, wait on WAKE for at most 0.1 s (a timeout is normal), then clear WAKE, then read the new events rows as before. main(): append WAKE.set and notify.publish to core.ON_COMMIT. on_startup: call notify.start(WAKE.set).
- notify.py (new module, one `cat >` command), only asyncio and os:
  - constants: host `127.0.0.1`, port 6379, channel `huddle`, retry 0.5 s; NODE = the `NODE_ID` environment value as text.
  - resp(parts): a RESP command: `*<number of parts>\r\n`, then per part `$<byte length>\r\n<part>\r\n`. PUBLISH from node 1 is exactly `*3\r\n$7\r\nPUBLISH\r\n$6\r\nhuddle\r\n$1\r\n1\r\n`; SUBSCRIBE is exactly `*2\r\n$9\r\nSUBSCRIBE\r\n$6\r\nhuddle\r\n`.
  - publish(): synchronous; only sets the module asyncio.Event PENDING (if start() ran). Never opens a socket, never awaits, never raises.
  - publisher task: forever: await PENDING, clear it; if it has no connection, open one (asyncio.open_connection) with a 0.5 s timeout; write resp(PUBLISH, huddle, NODE); drain; read one reply line with a 1 s timeout. An empty line or any exception: close and forget the connection, sleep 0.5 s (that publish is dropped). Catch Exception inside the loop so the task never ends.
  - subscriber task (gets wake): forever: open a connection (0.5 s timeout), write the SUBSCRIBE command, then read chunks of up to 4096 bytes; each non-empty chunk calls wake(); an empty chunk (Redis closed) or any exception: close, sleep 0.5 s, connect again. No parsing needed: any bytes mean "something was published".
  - start(wake): creates PENDING, creates the publisher and subscriber tasks on the running loop, returns them.

## Redis daemon

- **D6** supervisor.py starts redis-server as a child (D.1 loop, log `/tmp/huddle-redis.log`, cwd `/app/data`) with the arguments `--port 6379 --bind 127.0.0.1 --save "" --appendonly no` (the empty string is its own argument), and respawns it like a node. `PING` on 127.0.0.1:6379 answers `+PONG`. After SIGKILL of the owner of :6379, redis-server answers PING again, as a new PID. The check makes the outage last 2 s: after its first writes it holds port 6379 itself (it accepts and closes every connection, so a respawned redis-server exits with "Address already in use"; the supervisor just starts it again a second later), then allows 5 s for PING.

## Notifier

- **D7** After every commit that emitted at least one durable event, the node publishes on Redis channel `huddle` the message `<NODE_ID>` (text, e.g. `1` from :8001) within 1 s. One PUBLISH for several commits in a row is fine.
- **D8** Each node keeps one open connection that sent `SUBSCRIBE huddle`: with all three nodes and Redis up, `PUBSUB NUMSUB huddle` answers at least 3 (one per node; an irc.py subscriber also counts).

## Redis down changes nothing visible

- **D9** No request ever waits for Redis or fails because of it: while Redis is down (nothing listening on 6379, or connections closed at once), `POST /api/channels/{id}/messages` on every node -> 201 within 2 s, and GET requests -> 200. Only the background tasks touch the Redis socket; publish() only sets the Event. The check posts once on each node right after the kill, then again during the 2 s hold.
- **D10** While Redis is down, a message posted on any node reaches the subscribers on all three nodes within 1 s, with event_ids dense across the outage (the 0.1 s poll of the events table delivers it; Redis only made it faster). During the hold the check posts twice on node 0 only, then (1.2 s later) once on node 1 and once on node 2; each subscriber gets all seven outage posts in order.
- **D11** When Redis is back: within 3 s after it answers PING again, `PUBSUB NUMSUB huddle` is at least 3 again (each node retries every 0.5 s, no restart), a POST on node n publishes `n` again (D7), and subscribers keep getting dense event_ids.

The check kills only the PID that owns :6379 (found with `ss -ltnp`), waits for the respawn and leaves the cluster healthy. Its first part repeats the D.1 check.

Check: bash /spec/cluster/checks/check_cluster_2.sh

Next step, after this check shows 0 failed: D.3 delivery speed, `cat /spec/cluster/cluster-3.md`. Do not skip it, whatever a harness message lists.

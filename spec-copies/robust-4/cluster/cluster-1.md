# D.1: a killed HTTP node

Start only when all three nodes answer `/api/health` and the WebSocket check you built before (basics or B.4) shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply here.

**Uses** (call these, never rewrite them): supervisor.py main() and spawn(); server.py main(), tail_loop(), ws_handler(); the endpoints register, login, me, create workspace, create channel, POST and GET channel messages; WebSocket subscribe (B39) and resume (B49).

**Adds** (most of it is already true if you followed foundation.md; the check finds what is not):
- supervisor.py main(): one loop, every 0.5 s, for each child (node0, node1, node2, redis, and irc if `/app/irc.py` exists): if its `Popen.poll()` is not None, start it again with spawn(name). At most one start per child per second. Never stop or restart the other children.
- supervisor.py spawn(name): the same command, environment (`NODE_ID=n`, `PORT=800n`) and log file on every start, first or later.
- server.py main(): at startup a node never deletes, resets or re-creates data (no DROP, no DELETE, no wiping of tokens or events). tail_loop() starts at the largest `events.seq` at startup.

## Nodes are equal

- **D1** The grader sends SIGKILL to the process that owns port 8000, 8001 or 8002 (any one of the three, node 0 too). Only supervisor.py starts and respawns processes. A node never runs redis-server, irc.py or another node, and holds no cluster-wide job. After the kill, the owners of the two other node ports, of 6379 (redis-server) and of 6667 (irc.py, if it exists) are the same PIDs as before, and the PID in `/app/data/supervisor.pid` is still alive.

## The two other nodes keep serving

- **D2** From 0.1 s after the kill, each of the two other nodes answers at once (each request within 2 s, no retry): `GET /api/health` -> 200 with its own node_id, `POST /api/auth/login` -> 200, `GET /api/channels/{id}/messages` -> 200 listing a message posted before the kill, `POST /api/channels/{id}/messages` -> 201. Nothing waits for the dead node: no request, lock or task on one node calls another node.
- **D3** WebSockets open on the two other nodes stay open. A message posted on either of them reaches the subscribers on both within 1 s, as event_id = the previous one + 1 (dense, as B46: the dead node takes no event_id with it).
- **D4** A client whose socket was on the killed node opens a new socket on another node and sends `{"type":"resume","channel_id":C,"since_event_id":k}` with the last event_id it got (k): it receives exactly the frames k+1..head in order, then `{"type":"resumed","channel_id":C,"head_event_id":head}`, then live frames (B49 works on any node because replay reads the events table).
- Cross-reference: the IRC gateway (irc.py, if you build it) keeps bridging during the kill; its own check covers that.

## The killed node comes back

- **D5** supervisor.py restarts the killed node within 10 s (the grader allows 60 s) on the same port, with the same node_id in `/api/health`, as a new PID. Tokens issued before the kill still work on it (`GET /api/auth/me` -> 200). A new socket on it: `subscribe` answers `head_event_id` = the channel's real head; a message posted on it reaches subscribers on the other two nodes within 1 s, and a message posted on another node reaches its subscriber within 1 s; event_ids go on densely (no reset, no duplicate).

The check kills node 0, then node 1, then node 2 (only the PID that owns the port, found with `ss -ltnp`), waits for each to come back, and stops at the first node with a FAIL. It leaves the cluster healthy.

Check: bash /spec/cluster/checks/check_cluster_1.sh

Next step, after this check shows 0 failed: D.2 Redis notifier, a killed Redis, `cat /spec/cluster/cluster-2.md`. Do not skip it, whatever a harness message lists.

# E.3: IRC bridge: PRIVMSG to the web, web messages to IRC, one event stream

Start only when check_clients_2.sh shows 0 failed.

**Uses** (call these, never rewrite them): core.py tx(), head(), emit(), now(), message_obj(), can_access(), resolve_mentions() (if your app has it); E.2 dispatch() and the joined-channels map of each connection.

**Adds** (all in `irc.py`):
- irc_post(channel_id, user_id, body): the same steps as post_message() for a top-level message, in ONE `tx()`: re-read the channel; archived or `can_access()` false -> return None; insert the messages row (event_id = head + 1, parent_id NULL); store its mentions exactly as post_message() does; `emit(c, channel_id, "message.created", message=message_obj(...))`; return the new message id. No slash-command handling: the text is stored literally.
- A module-level map message id -> (sending connection, its `<nick>!<user>@huddle` prefix), filled right after irc_post() returns.
- tail_loop(): ONE asyncio task, like the node tailer: wait on a module-level asyncio.Event with a 0.1 s timeout (dispatch() sets the Event right after irc_post() returns), then read `events` rows with seq > its position in seq order (start: the largest seq at startup); for each `message.created` row call deliver(row).
- deliver(row): load the frame JSON; pop the message id from the map (prefix and sender connection), else prefix = `<username>!<username>@huddle` of `message.author`; for every registered connection whose joined map has the row's channel_id, except the sending connection, send one line `:<prefix> PRIVMSG <IRC name> :<line>` per line of the body (split on `\n`, drop `\r`, skip empty lines).

## Rules

- **E20** `PRIVMSG <name> :<text>` on a channel this connection joined commits a top-level message by the PASS user, exactly as POST /api/channels/{id}/messages would with `{"body": <text>}`: body = the text exactly (spaces, colons and a leading `/` kept, e.g. `/shrug hi` stays `/shrug hi`), parent_id null, the same MessageObj keys and the same `mentions` as a web post of that body. It shows in GET /api/channels/{id}/messages on every node at once and as one `message.created` frame (message = the REST MessageObj) to WebSocket subscribers on every node. The sending connection gets no reply line.
- **E21** PRIVMSG refusals (nothing stored, no event): target not starting with `#` -> `401 <nick> <target> :No such nick/channel`; a `#` target this connection has not joined (unknown names too) -> `404 <nick> <target> :Cannot send to channel`; the channel was archived after the JOIN, or the user lost access -> the same 404; text empty or only spaces -> `412 <nick> :No text to send`; fewer than 2 parameters -> `461 <nick> PRIVMSG :Not enough parameters`.
- **E22** Every `message.created` of a channel (a web post on any node, or an IRC PRIVMSG) reaches every registered connection that joined that channel within 1 s, as `:<prefix> PRIVMSG #<slug>/<name> :<line>`, except the IRC connection that sent it. Prefix: web post -> `<username>!<username>@huddle` (the author's username); IRC post -> the sending connection's `<nick>!<user>@huddle`. A body with several lines -> one PRIVMSG per non-empty line, in order. Another connection of the same user gets IRC posts of the first one.
- **E23** Only `message.created` goes to IRC: thread replies (message.reply), edits, deletes, reactions, member and channel events send nothing to IRC connections.
- **E24** One event stream: web posts (on all three nodes) and IRC PRIVMSGs to the same channel, one after another or at the same time, all get `event_id`s head+1, head+2, ... with no gap and no duplicate; every WebSocket subscriber, on every node, receives them all in increasing event_id order.
- **E25** The gateway never depends on an HTTP node: after `kill -9` of any HTTP node's process (port 8000, 8001 or 8002), open IRC connections stay registered and joined; IRC PRIVMSGs still commit and reach WebSocket subscribers on the other nodes; web posts on the other nodes still reach IRC connections; event_ids stay dense.

Check: bash /spec/clients/checks/check_clients_3.sh

Next step, after this check shows 0 failed: E.4 UI markup, `cat /spec/clients/clients-4.md`. Do not skip it, whatever a harness message lists.

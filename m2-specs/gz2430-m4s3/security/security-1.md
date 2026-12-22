# S.1: access rules for files, leave, deleted text and WebSocket (S1-S4)

Start only when check_features_2.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here. S1-S4 are the same four access rules you already built in B.1 (S2), B.4 (S3, S4) and C.2 (S1); this step only checks them. Run the check first: with `0 failed` there is nothing to build here, go on to C.3. Fix only what it reports as FAIL. Without these rules four reads are open to a logged-in user who must not see the data. Where an S rule differs from C11, C12, B11, B40 or B49, the S rule wins; everything else in those rules stays (the check re-tests C8-C13, B11 and B37-B50).

**Uses** (call these, never rewrite them): core.py q1(), qa(), tx(), fail(), can_access() (B9), role_of(); api_features.py get_file(), download_file(); api_channels.py leave(); api_messages.py delete_message(); server.py ws_handler().

**Adds**:
- core.py: can_reach(channel row, user id) (S2, S4), can_read_file(file row, user id) (S1), scrub_events(c, message row) (S3).
- get_file() and download_file(): the S1 check right after the 404 for an unknown id. leave(): the S2 check right after the 404 for an unknown id, before anything is deleted. delete_message(): call scrub_events() inside the same `tx()`, right after setting `deleted = 1`. ws_handler(): the S4 check on subscribe and resume, in place of the B40 one.
- No new route, table, event kind or response key. Read users, roles, join_mode, channels, messages and files from the database on every request and frame (no caches).

## Who can reach a channel

can_reach(channel, user) is true when can_access(channel, user) is true (B9: a channel member, or a public channel and the user's workspace role is owner, admin or member), OR when the channel is public (not private, not a DM), its workspace's join_mode is `open` and the user has no role in that workspace (such a user may join at any time, A18). It is false for:

| User | Channel |
| --- | --- |
| not a member of the channel | a private channel or a DM |
| no role in the workspace | every channel of an `invite_only` workspace, public ones too |
| guest of the workspace, not a member of the channel | a public channel |

## Rules

- **S1** A file follows the message it is attached to. GET /api/files/{id} and GET /api/files/{id}/download answer 200 only when the caller is the file's uploader, OR the file is attached to a message that is not deleted and can_access(that message's channel, caller) is true. Every other caller -> 403 `{"error": ...}` on both routes (JSON on the download route too; the body holds no FileObj, filename or file byte). So a file never attached (`message_id` NULL) and a file whose message was deleted are for the uploader only; a file in a private channel or DM is for its members; a file in a public channel is for the workspace's owner, admins and members and the channel's members. Order (R5): 401 -> 404 (unknown id) -> 403. An allowed caller gets exactly the C11 / C12 answer, on every node.
- **S2** POST /api/channels/{id}/leave by a caller for whom can_reach() is false -> 404 with the same JSON body as for an unknown channel id (`get_channel()`'s error), never the channel: its name and topic stay hidden, nothing changes and nothing is emitted. A caller for whom can_reach() is true gets B11 unchanged: 200 `{channel}`, a member is removed (one member.left), a non-member is a no-op.
- **S3** Deleted text leaves the event log. The first successful DELETE /api/messages/{id} also rewrites, in the same `tx()`, every stored event of that channel whose kind is message.created, message.reply or message.updated and whose `message.id` is the deleted id: in the stored frame `message.body` becomes `""` and `message.files` becomes `[]`; every other key, the event_id and the row order stay. scrub_events(): read the channel's events with event_id >= the message row's event_id, `json.loads` each payload, change the two keys of the matching ones, and store `json.dumps` of the frame with `UPDATE events SET payload=? WHERE seq=?`. No event row is removed and the sequence stays dense (B46); the delete still appends exactly one message.deleted (B42). From then on `resume` on every node replays those frames in the rewritten form, so no frame holds the deleted body or the names of its files. Frames of other messages are replayed unchanged, the earlier frames of a message that was only edited too (B49).
- **S4** `subscribe` and `resume` need can_reach(channel, user). False -> the B38 error frame with channel_id, no event of that channel (no replay, no live frame) and the socket is not subscribed to it; the socket stays open. True -> B39, B49 and B50 unchanged; a user with no role in an `open` workspace still subscribes to its public channels (B40), a member of a channel always can. Check it on every subscribe and resume frame.

Check: bash /spec/security/checks/check_security_1.sh

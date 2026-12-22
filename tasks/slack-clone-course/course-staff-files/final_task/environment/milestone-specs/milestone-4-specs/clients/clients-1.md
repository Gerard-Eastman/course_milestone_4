# E.1: message edit and delete

Start only when the checks of the earlier stages show 0 failed. R1-R11 and M0 in /spec/foundation.md apply to both endpoints. If api_messages.py already has edit_message() and delete_message() (B42), only run the check below; fix what it reports.

**Uses** (call these, never rewrite them): core.py tx(), emit(), now(), message_obj(), get_channel(), not_archived(), role_of(); the post_message() handler of POST /api/channels/{id}/messages.

**Adds**:
- `api_messages.py`: edit_message() for PATCH /api/messages/{id}, delete_message() for DELETE /api/messages/{id}. A delete sets `deleted = 1` on the messages row (never removes it).
- Every list query (history, replies, search) and reply_count skip rows with `deleted = 1`; every lookup of a message by path id treats a deleted row as unknown (404), except PATCH (409, E2) and DELETE (200, E3).

## Endpoints

- PATCH /api/messages/{id} `{body}` -> 200 `{message}` (the full MessageObj after the edit)
- DELETE /api/messages/{id} (no body) -> 200, exactly `{"deleted": true}`

Order of the checks inside each handler (R5): 401 -> 404 (unknown id) -> 423 (archived channel) -> 403 (not allowed) -> 400 (body) -> 409 (deleted, PATCH only). Every refused request changes nothing and emits nothing.

## Rules

- **E1** PATCH by the message's author with a valid body -> 200 `{message}`: body = the new body exactly as sent; `edited_at` = now (R7 format, never null after an edit); id, author_id, parent_id and created_at unchanged. A never-edited message has `edited_at` null. History, replies and every node show the edited body and the same edited_at. Replies are edited the same way.
- **E2** PATCH refusals: no token -> 401; unknown id -> 404; channel archived -> 423; caller is not the author (the workspace owner too) -> 403; body missing, not a string, or with no non-whitespace character (`""`, `"   "`, `null`, `123`, no request body) -> 400; message deleted (caller is its author) -> 409.
- **E3** DELETE by the author or by the workspace's current owner -> 200 exactly `{"deleted": true}`. Any other user -> 403. A repeat on a deleted message (author or owner) -> the same 200 `{"deleted": true}`. No token -> 401; unknown id -> 404; channel archived -> 423.
- **E4** A deleted message disappears: not in GET /api/channels/{id}/messages, not in GET /api/messages/{parent}/replies, and its parent's reply_count drops by 1. GET /api/messages/{id}/replies of a deleted message -> 404; a reply with `parent_id` = a deleted message -> 404. POST /api/messages/{id}/reactions on a deleted message -> 404 (when the app has that route).
- **E5** Events (WebSocket durable frames, same dense per-channel event_id sequence as every other event): a successful PATCH -> exactly one `message.updated` with `message` = the MessageObj of the PATCH response. The first successful DELETE -> exactly one `message.deleted` with `message_id`, `parent_id` (null for a top-level message, the parent's id for a reply) and `message` = `{id, channel_id, parent_id}`. A repeated DELETE and every refused PATCH or DELETE emit nothing. (With S3, a `message.updated` frame not yet sent when its message is deleted goes out with body `""`; that is correct.)

Check: bash /spec/clients/checks/check_clients_1.sh

Next step, after this check shows 0 failed: E.2 IRC gateway, `cat /spec/clients/clients-2.md`. Do not skip it, whatever a harness message lists.

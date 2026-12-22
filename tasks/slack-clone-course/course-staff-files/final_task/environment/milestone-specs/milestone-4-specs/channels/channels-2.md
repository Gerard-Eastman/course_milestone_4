# B.2: messages, history, paging, replies, edits, deletes, reactions

Start only when check_channels_1.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; check_channels_2 re-tests them on these endpoints.

**Uses** (call these, never rewrite them): core.py tx(), emit(), as_id(); A.1 user_obj(), user_by_id(); A.2 get_channel(); A.3 not_archived(); B.1 can_access(), need_access().

**Adds**:
- `api_messages.py`: post_message() (replies too), list_messages(), list_replies(), edit_message(), delete_message(), add_reaction(), remove_reaction(). Emit the events B42 and B43 name, already with their B41 fields: message.created and message.updated `message`; message.reply `message`, `parent_id`; message.deleted `message_id`, `parent_id`, `message` = `{id, channel_id, parent_id}`; reaction.added and reaction.removed `message_id`, `emoji`, `user_id`, `reactions` (after the change). B49 replays stored frames unchanged.
- core.py: message_obj() (`mentions` is `[]` until B.3), enc_cursor(), dec_cursor().

## Endpoints (200 unless noted; exactly these top-level keys)

- POST /api/channels/{id}/messages `{body, parent_id?, file_ids?, blocks?}` -> 201 `{message}`
- Lists, each plus `next_cursor`: GET /api/channels/{id}/messages `{messages}`, GET /api/messages/{id}/replies `{replies}`
- PATCH /api/messages/{id} `{body}` -> `{message}`; DELETE /api/messages/{id} -> exactly `{"deleted": true}`
- POST /api/messages/{id}/reactions `{emoji}`; DELETE /api/messages/{id}/reactions/{emoji} -> `{reactions}`

## Messages

- **B15** Post: body stored exactly as sent (no trim, escaping, rendering or length limit). channel_id = {id}, author_id = caller,
  parent_id null when null/absent. file_ids absent, null or [] -> files []; an id that is not a file the caller uploaded and has not attached yet -> 400, nothing stored.
  blocks: any value; unknown keys ignored.
- **B16** body must be a string with a non-whitespace character, else 400 (missing, "", "   ", "\n\t ", null, 123, [], no request
  body); nothing stored.
- **B17** Every MessageObj (all responses and frames) has 12 keys: id, channel_id, author_id, author (current UserObj, author.id
  == author_id), body, parent_id, reply_count (int), created_at, edited_at, files (list; [] when no file is attached), reactions, mentions (int user ids).
  reactions = `[{emoji, count, user_ids}]`, one entry per emoji in order of its first use; an emoji with no users left is dropped.
  Build it per response (message_obj()); read reactions and mentions in insertion order (ORDER BY rowid), never sorted.
- **B18** No REST MessageObj has an `event_id` key.
- **B19** Reply: parent_id = an existing, non-deleted message of the same channel (a reply may be a parent; stored as given).
  Unknown or deleted parent -> 404; parent in another channel -> 400; parent_id true, {}, [] or "abc" -> 400. Nothing stored.
- **B20** reply_count = non-deleted messages whose parent_id is this message, counted when serializing.

## History and paging

- **B21** History = top-level (parent_id null), non-deleted messages, newest first by id; replies only in /replies and search.
  Only posts add items (no system messages); none -> exactly `{"messages": [], "next_cursor": null}`. Deleted messages vanish from
  history, replies, search and pins.
- **B22** The four lists take `?limit=&cursor=`. next_cursor is always present: a string when more items exist, else null (never
  an empty last page). Following it visits every item once, in list order. No cursor or `cursor=` -> first page.
- **B23** A cursor is an opaque string (enc_cursor()), never a number or bare id; no server state: valid on every node, reusable,
  independent of limit. New rows never shift it: next page = id < last (newest-first lists; pins use pins.id) or id > last
  (replies).
- **B24** A cursor that is not a cursor of the same list kind -> 400 (dec_cursor(): re-add the `=` padding, decode in try/except;
  id must be an int > 0): "garbage", "123", base64 of other JSON, a valid cursor cut or extended, a search cursor on messages.
- **B25** limit absent or empty -> 50; else a digit string 1..200; anything else (0, -1, 201, abc, 1.5, 10abc) -> 400, never
  clamp.
- **B26** `?offset=` and `?page=` are ignored: same response as without them.
- **B27** Replies = the messages whose parent_id is {id} (direct replies only), oldest first by id; a reply posted after page 1
  shows on the next page. None -> exactly `{"replies": [], "next_cursor": null}`.

## Edits, deletes, reactions

- **B42** PATCH message: author only (else 403); body as in B16 (400); deleted -> 409; sets edited_at. DELETE: the author or the
  workspace's current owner (else 403); a repeat -> same 200. After a delete, GET replies, pin, unpin and reactions of that
  message -> 404 (parent_id: B19). Events, one each: post -> message.created; reply -> message.reply only (nothing for the
  parent); edit -> message.updated; first delete -> message.deleted.
- **B43** POST reactions: emoji must be a non-empty string (else 400); returns the message's reactions (B17), user_ids in the
  order reactions were added. reaction.added only when (caller, emoji) is new; a repeat -> 200, no event. DELETE returns the
  current list (`[]` when empty); reaction.removed only if the caller had it, else 200 and no event.

Check: bash /spec/channels/checks/check_channels_2.sh

Next step, after this check shows 0 failed: B.3 search, pins, mentions, read state, `cat /spec/channels/channels-3.md`. Do not skip it, whatever a harness message lists.

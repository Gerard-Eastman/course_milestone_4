# E.7: msgs.js: messages, edit/delete, threads, reactions, live updates

Start only when check_clients_6.sh shows 0 failed.

**Uses**: E.6 S, $(), show(), setError(), api(), errText(), updateChannel(); E.6 openChannel() calls loadMessages(), logout() calls
closeSocket(). API: `GET /api/channels/{id}/messages?limit=100` (newest first), `POST /api/channels/{id}/messages {body, parent_id?}`,
`PATCH /api/messages/{id} {body}`, `DELETE /api/messages/{id}`, `GET /api/messages/{id}/replies?limit=200` (oldest first),
`POST /api/messages/{id}/reactions {emoji}` and `DELETE /api/messages/{id}/reactions/{encoded emoji}` (both `{reactions}`),
WebSocket `ws://<location.host>/api/ws?token=<token>`, client frame `{"type":"subscribe","channel_id":id}`.

**Adds**: `/app/static/msgs.js` in 2 commands: `cat >` down to deleteMessage(), then `cat >>` with the rest. Elements made by JS
get these tids: `message`, `message-avatar`, `message-author`, `message-time`, `message-edited`, `message-body`, `reaction-chip`,
`reply-count`, `message-toolbar`, `reaction-button`, `open-thread-btn`, `edit-message-btn`, `delete-message-btn`, `edit-input`,
`edit-save`, `edit-cancel`, `channel-empty`, `thread-reply`, `thread-reply-body`. All buttons are type button.

| Function | What it does |
|---|---|
| (top) | S.msgs = empty object (id -> MessageObj of the open channel); S.thread = null (open thread's parent id); S.seenReplies = empty object; globals sock = null, pickerFor = null, COLORS = `#e01e5a #2eb67d #ecb22e #36c5f0 #4a154b #1264a3 #e8912d #7c3085` |
| `el(tag, testid, cls, text)` | createElement; sets `dataset.testid`, className, textContent when given |
| `fmtTime(iso)` | en-US local time, hour numeric, minute 2-digit (toLocaleTimeString), e.g. "3:07 PM"; a day other than today gets the en-US short month + day ("Nov 8") and a space in front |
| `rowOf(id)` | the element in message-list with `data-message-id` = id |
| `messageRow(m)` | div tid `message` `.message`, `data-message-id`. name = author display_name, else username. 1) div tid `message-avatar` `.avatar`: first letter of name uppercased, background COLORS[author_id % 8]. 2) div `.content`: div `.meta` [span tid `message-author` `.author` name; span tid `message-time` `.time` fmtTime(created_at), title created_at; span tid `message-edited` `.edited` "(edited)" only if edited_at]; div tid `message-body` `.body` body; div `.reactions`, per reaction a button tid `reaction-chip` `.chip` (+ ` mine` if S.user.id in user_ids), `data-emoji`, text emoji + space + count, click toggleReaction(m.id, emoji); if reply_count > 0 a button tid `reply-count` `.replies` "1 reply" / "N replies", click openThread(m.id). 3) div tid `message-toolbar` `.toolbar`: button tid `reaction-button` "😀 React" (click: stopPropagation, openPicker(m.id, button)); tid `open-thread-btn` "💬 Reply" (openThread); tid `edit-message-btn` "Edit" only if author_id is S.user.id (startEdit); tid `delete-message-btn` "Delete" if author_id is S.user.id or S.ws.owner_id is S.user.id (deleteMessage) |
| `renderEmpty()` | message-list has a `message` row: remove `channel-empty`; has none and no `channel-empty`: append div tid `channel-empty` `.empty` "No messages in #<name> yet. Be the first to say hello!" |
| `renderMessages()` | empty message-list; append messageRow of each S.msgs value by ascending id; renderEmpty(); scroll to bottom |
| `upsert(m)` | ignore unless S.cur, m.channel_id is S.cur.id and m.parent_id is null. S.msgs[m.id] = m; replace its row by messageRow(m), or else append it, renderEmpty(), scroll to bottom |
| `removeRow(id)` | delete S.msgs[id]; remove the row; S.thread is id: closeThread(); renderEmpty() |
| `loadMessages()` | async. c = S.cur; closeThread(); closePicker(); clear composer-error; S.msgs = {}; empty message-list; GET messages; S.cur is not c any more: return; store them in S.msgs; renderMessages(); subscribe(c.id) |
| `sendMessage(e)` | preventDefault. body = message-input value; only whitespace: composer-error "Type a message first: empty messages are not sent.", return (nothing posted). POST `{body}`; not 201: composer-error (423 -> "This channel is archived.", else errText). 201: empty the input; data.message not null: upsert; data.channel: updateChannel |
| `startEdit(id)` | row already has `.edit`: return. Hide its message-body; after it insert div `.edit`: textarea tid `edit-input` (value body), button tid `edit-save` "Save", button tid `edit-cancel` "Cancel". Save, or Enter without Shift (preventDefault): saveEdit(id, value). Cancel or Escape: upsert(S.msgs[id]). Focus the textarea |
| `saveEdit(id, text)` | blank: return. PATCH `{body: text}`; 200: upsert(data.message); else composer-error errText |
| `deleteMessage(id)` | DELETE at once, no confirmation; 200: removeRow(id); else composer-error errText |
| `replyRow(m)` | div tid `thread-reply` `.message`, `data-message-id`; avatar and meta (author, time) as messageRow; div tid `thread-reply-body` `.body`; no toolbar |
| `openThread(id)` | p = S.msgs[id] (none: return). S.thread = id; thread-parent holds only replyRow(p); empty thread-replies; show thread-panel; focus thread-input; GET replies; S.thread still id: per reply set S.seenReplies[its id], append replyRow unless its row is there |
| `closeThread()` | S.thread = null; hide thread-panel |
| `addReply(m)` | seen: return; mark seen. Parent S.msgs[m.parent_id]: reply_count + 1, upsert(parent). S.thread is m.parent_id: append replyRow(m) to thread-replies |
| `sendReply(e)` | preventDefault. Blank body or no S.thread: return. POST `{body, parent_id: S.thread}`; 201: empty thread-input, addReply(data.message) |
| `openPicker(id, btn)` | pickerFor = id; show emoji-picker; set its style top/left (px) just below btn, right edges aligned, kept 8 px inside the window |
| `closePicker()` | pickerFor = null; hide emoji-picker |
| `setReactions(id, list)` | S.msgs[id] exists: its reactions = list, upsert it |
| `react(id, emoji)` | POST reactions `{emoji}`; 200: setReactions(id, data.reactions) |
| `toggleReaction(id, emoji)` | S.user.id in that emoji's user_ids: DELETE (encodeURIComponent(emoji)), 200: setReactions; else react(id, emoji) |
| `subscribe(cid)` | no sock: connectSocket() (onopen subscribes S.cur); sock.readyState 1: send `{"type":"subscribe","channel_id":cid}` |
| `connectSocket()` | sock set or no S.token: return. open a WebSocket to `ws://` (`wss://` on https) + location.host + `/api/ws?token=` + the URL-encoded token and keep it in sock. onopen: subscribe S.cur.id. onmessage: JSON.parse (error: ignore) -> onFrame. onclose: if it is still sock: sock = null; after 1000 ms, if S.token and S.cur and no sock: loadMessages() (reconnects) |
| `closeSocket()` | s = sock; sock = null; close s (no reconnect) |
| `onFrame(f)` | f.channel and type `channel.updated`, `channel.archived` or `channel.unarchived`: updateChannel(f.channel). Then only if f.channel_id is S.cur.id: `message.created`, `message.updated` -> upsert(f.message); `message.reply` -> addReply(f.message); `message.deleted` -> f.parent_id set: parent reply_count - 1 (not below 0) + upsert, remove the reply's row from thread-replies; else removeRow(f.message_id); `reaction.added`, `reaction.removed` -> setReactions(f.message_id, f.reactions) |
| `wireMessages()` | composer submit -> sendMessage; message-input keydown Enter without Shift: preventDefault and requestSubmit() the composer form; thread-form submit -> sendReply; thread-input Enter the same with thread-form; close-thread -> closeThread; each emoji-option click: id = pickerFor, closePicker(), react(id, data-emoji); document click outside emoji-picker -> closePicker(); document keydown Escape -> closePicker() |
| (last line) | register wireMessages as a `DOMContentLoaded` listener of document |

Rows are always redrawn from S.msgs by upsert(); never patch parts of a row.

## Rules

- **E55** An empty channel shows channel-empty in message-list: visible, real words, no `message` rows.
- **E56** Enter in message-input, or send-btn, posts: one `message` row with that `message-body` (never twice), the input empties,
  channel-empty goes.
- **E57** A blank message (spaces) is not posted; composer-error shows a visible, non-empty reason.
- **E58** Each row shows message-avatar (at least 16x16 px), message-author (display name), message-time human-readable like
  "3:07 PM" (never ISO) and message-body.
- **E59** Hovering your own row shows reaction-button, open-thread-btn, edit-message-btn and delete-message-btn inside it.
- **E60** edit-message-btn opens edit-input with the body; Enter saves: new body, message-edited containing "edited"; server
  has the body and edited_at.
- **E61** delete-message-btn deletes at once (no dialog): the row goes and the server no longer lists it.
- **E62** After a hard reload the last opened channel reopens (`huddle.channel`); edits keep "(edited)", deletes stay gone.
- **E63** open-thread-btn opens thread-panel right of message-list (both visible) with the parent's text; thread-send or Enter
  posts a reply shown as thread-reply-body in the panel (not in message-list); the parent's reply-count reads "1 reply", then
  "2 replies"; close-thread hides the panel.
- **E64** reaction-button opens emoji-picker: 6+ emoji-option buttons in a grid (2+ rows, 2+ columns). A click closes it and the
  row shows a reaction-chip with that emoji and 1; clicking your own chip removes your reaction.
- **E65** Without reload, within 3 s, another user's changes on any node show: new message (their display name), edit (body +
  message-edited), reaction (chip + count), thread reply (reply-count bumps), delete (row goes).

Check: bash /spec/clients/checks/check_clients_7.sh

Next step, after this check shows 0 failed: E.8 UI settings, `cat /spec/clients/clients-8.md`. Do not skip it, whatever a harness message lists.

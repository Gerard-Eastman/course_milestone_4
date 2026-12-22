# C.3: slash commands (C14-C20)

Start only when check_features_2.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply here; check_features_3 re-tests them.

**Uses** (call these, never rewrite them): core.py tx(), fail(), parse_body(), emit(), role_of(), is_ch_member(), not_archived(), need_access(), channel_obj(), user_obj(); api_channels.py add_channel_member() (inserts a membership; member.joined only when it inserted one).

**Adds** (all in `api_messages.py`; post_message() calls them):
- command_of(raw body bytes) -> (command, text), or (None, None) when the body is not a command (C14). It never raises: a body it cannot parse is (None, None).
- side_effect_command(c, channel row, caller id, command, text) -> the 201 response of C17-C20.
- post_message() order: get_channel (404); not_archived (423) unless command_of() gives `unarchive`; need_access (403); body, parent_id and file_ids checks (400/404, as before); then the command step below; then the normal insert.

## Parsing

- **C14** A body is a command when its first character is `/` and its second is not `/`. command = the characters after the `/` up to the first whitespace (or the end; may be empty); text = everything after the command with leading and trailing whitespace removed. Commands are exactly `me`, `shrug`, `topic`, `invite`, `archive`, `unarchive` (lowercase, case-sensitive). Any other command (`/`, `/ me`, `/ME`, `/foo`) -> 400; nothing stored, no event. A body starting with `//` is a normal message, stored unchanged (`//literal` stays `//literal`). Commands work the same in top-level posts and replies.

## Message commands (201 `{message}` like a normal post)

- **C15** `/me <text>`: a normal message; body stored exactly as sent (`/me waves` stays `/me waves`). `/me` with empty text (`/me`, `/me   `) -> 400.
- **C16** `/shrug <text>`: a normal message with body = text + one space + the emoticon; empty text -> body = the emoticon alone. The emoticon is these 9 characters: U+00AF (macron), backslash, underscore, `(`, U+30C4 (katakana tsu), `)`, underscore, `/`, U+00AF. In Python source write it with escapes: `"¯\\_(ツ)_/¯"`. Example: `/shrug  ok then ` -> `ok then ¯\_(ツ)_/¯`.

## Side-effect commands

- **C17** `/topic`, `/invite`, `/archive`, `/unarchive` store no message and emit no message.created: 201 with exactly the keys `{"message": null, "channel": <ChannelObj after the change>}`; `/invite` adds `"invited_user": <UserObj>`.
- **C18** `/topic <text>`: topic = text (empty text sets `""`; more than 250 chars -> 400). The caller must be a channel member or the workspace owner, else 403. Emits one `channel.updated` with `channel`.
- **C19** `/invite @<username>`: text must be exactly `@` + a username; that user must exist and be a member of the channel's workspace, else 400. add_channel_member() (member.joined only if the user was not in the channel). Afterwards the user can read and post in the channel (private too).
- **C20** `/archive`, `/unarchive` (text ignored): workspace owner only, else 403. Set is_archived; emit `channel.archived` / `channel.unarchived` only when the value changed (a repeat -> 201, no event). In an archived channel every post -> 423 except `/unarchive`: by the owner -> 201, unarchived; by anyone else -> 403.

Check: bash /spec/features/checks/check_features_3.sh

Next step, after this check shows 0 failed: C.4 groups, @group, @here, @channel, `cat /spec/features/features-4.md`. Do not skip it, whatever a harness message lists.

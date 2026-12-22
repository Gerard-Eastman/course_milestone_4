# E.4: web UI markup: api_static.py and index.html with every pinned hook

Start only when check_clients_3.sh shows 0 failed. The UI is graded in Chromium at 1280x900 by a Playwright gate (exact
`data-testid`s, DOM ids, computed colours) and by a vision agent that signs up, chats and clicks like a person. You cannot see
the page: follow this text literally; the checks drive a real Chromium for you.

**Uses**: server.py index(): `GET /` returns `/app/static/index.html` as `text/html`, read from disk on every request (if server.py
has no `GET /` route, add it now).

**Adds** (2 commands, one file each, `cat > file <<'EOF'`):
- `/app/api_static.py`: `routes` with static_file() for `GET /static/{name}`; server.py loads its routes like every api module
  (if server.py lists the modules by name, add `api_static`).
- `/app/static/index.html`: all markup below.

## The UI files

| File | Stage | What |
|---|---|---|
| `static/index.html` | E.4 | markup; head: meta charset `utf-8`, meta viewport `width=device-width, initial-scale=1`, title "Huddle", stylesheet link `/static/app.css`; at the end of body 3 plain script tags (no defer, no module): `/static/app.js`, `/static/msgs.js`, `/static/settings.js` |
| `static/app.css` | E.5 | all CSS |
| `static/app.js` | E.6 | state, api(), auth, workspaces, channel list |
| `static/msgs.js` | E.7 | messages, edits, threads, reactions, live updates |
| `static/settings.js` | E.8 | channel and workspace settings |

Plain browser JS and CSS: no framework, CDN or build step, no inline `on...=` attributes. Classic scripts: top-level `var` and
`function` are global and later files call earlier ones.

- **E40** `GET /static/{name}` (no token: it is outside `/api/`) returns `/app/static/{name}` read on every request, with
  `Content-Type` by extension: `.css` `text/css; charset=utf-8`, `.js` `application/javascript; charset=utf-8`, `.html`
  `text/html; charset=utf-8`, else `application/octet-stream`; header `Cache-Control: no-store`. name must fully match
  `[A-Za-z0-9_-][A-Za-z0-9_.-]*` and be an existing file, else 404 `{"error": "not found"}`. `GET /` is 200 `text/html` on all 3 nodes.

## index.html, top to bottom

Notation: `[x]` = `data-testid="x"`; `#x` = also `id="x"` on that same element (no extra wrapper); `.x` = class; **hidden** = the boolean `hidden` attribute; "text" =
visible text. Every button is `type="button"` unless marked **submit**. Every form has `autocomplete="off"`. "label L + input"
= the input inside a label whose text is L. Error paragraphs are `p .error`, `role="alert"`, empty, **hidden**.

**1.** div `#auth-modal [auth-modal] .overlay` (visible), holding div `.card`:
- h1 `.brand` "Huddle"; h2 `[auth-title]` "Sign in"
- form `[auth-form]`: label "Username" + input `[auth-username]` name `username`; label `[auth-display-name-row]` **hidden**
  "Display name (optional)" + input `[auth-display-name]` name `display_name`; label "Password" + input `[auth-password]` name
  `password` type `password`; error p `[auth-error]`; button **submit** `[auth-submit]` role primary "Sign in"
- after the form: button `.link [auth-toggle]` "New here? Create an account"

**2.** div `#workspace-panel [workspace-panel] .overlay` **hidden**, holding div `.card`:
- h2 "Workspaces"; p `.muted [workspace-empty-copy]` "You are not in a workspace yet. Create one or join one with an invitation code."
- div `[workspace-list]` (empty); button `[empty-state-create-workspace]` role primary "Create a workspace"
- form `[workspace-create-form]`: label "Workspace name" + input `[workspace-create-name]` name `name`; label "URL slug (optional)"
  + input `[workspace-create-slug]` name `slug`; error p `[workspace-create-error]`; button **submit** `[workspace-create-submit]`
  role primary "Create workspace"
- form `[join-workspace-form]`: label "Invitation code or workspace slug" + input `[join-workspace-input]` name `code`; error p
  `[join-workspace-error]`; button **submit** `[join-workspace-submit]` role primary "Join workspace"
- button `.link [workspace-panel-close]` **hidden** "Back to my workspace"

**3.** div `#app [app-shell]` **hidden**, holding 3 panes:
- aside `.sidebar [sidebar]`: div `.ws-head` (div `.ws-name [workspace-header]` empty; button `[workspace-settings-btn]` role
  secondary "Settings"); button `.link .side-link [switch-workspace-btn]` "Switch or add workspace"; div `.side-head` (span
  "Channels"; button `[new-channel-btn]` role secondary "+ New"); nav `[channel-list]` empty; div `.side-head` (span "Direct
  messages"); nav `[dms-list]` holding div `.side-muted` "No direct messages yet"; div `.me` (span `[current-user]` empty; button
  `[logout-btn]` role danger "Log out")
- main `.pane`: header `.ch-head` (div holding h2 `[channel-title]` empty and div `.ch-topic [channel-topic]` empty; button
  `[channel-settings-btn]` role secondary "Channel settings"); div `.messages [message-list]` empty; form `.composer [composer]`
  (textarea `[message-input]` name `body` rows 2 placeholder "Write a message"; button **submit** `[send-btn]` role primary
  "Send"; error p `[composer-error]`)
- aside `.thread [thread-panel]` **hidden**: header `.thread-head` (h3 "Thread"; button `[close-thread]` role secondary "Close");
  div `.thread-parent [thread-parent]`; div `.thread-replies [thread-replies]`; form `.composer [thread-form]` (textarea
  `[thread-input]` name `body` rows 2 placeholder "Reply in thread"; button **submit** `[thread-send]` role primary "Reply")

**4.** div `#create-channel-modal [create-channel-modal] .overlay` **hidden**, div `.card`: h2 "Create a channel"; form
`[create-channel-form]`: label "Name" + input `[create-channel-name]` name `name`; label `.check` holding checkbox input
`[create-channel-private]` name `is_private` and text "Make private"; error p `[create-channel-error]`; div `.row` (button
**submit** `[create-channel-submit]` role primary "Create"; button `[create-channel-cancel]` role secondary "Cancel").

**5.** div `#channel-settings-modal [channel-settings-modal] .overlay` **hidden**, div `.card`: div `.row .between` (h2
`[channel-settings-title]` empty; button `[channel-settings-close]` role secondary "Close"); form `[channel-topic-form]`: label
"Topic" + input `[channel-topic-input]` name `topic`, button **submit** `[channel-topic-submit]` role primary "Save topic"; h3
"Members"; ul `.list [channel-members-list]`; form `[channel-add-member-form]`: label "Add a workspace member by username" + input
`[channel-add-member-input]` name `username`, button **submit** `[channel-add-member-submit]` role primary "Add member"; error p
`[channel-settings-error]`; div `.row` (button `[archive-channel-btn]` role danger "Archive channel"; button
`[unarchive-channel-btn]` role secondary **hidden** "Unarchive channel").

**6.** div `#workspace-settings-modal [workspace-settings-modal] .overlay` **hidden**, div `.card .wide`: div `.row .between` (h2
"Workspace settings"; button `[workspace-settings-close]` role secondary "Close"); div `.tabs` with buttons `.tab`
`[settings-tab-members]` "Members", `.tab [settings-tab-invitations]` "Invitations", `.tab [settings-tab-general]` "General";
error p `[workspace-settings-error]`; then 3 sections:
- section `[settings-pane-members]` (visible): ul `.list [members-list]`
- section `[settings-pane-invitations]` **hidden**: button `[create-invitation-btn]` role secondary "New invitation"; form
  `#create-invitation-form [create-invitation-form]` **hidden**: label "Max uses" + input `[invitation-max-uses]` name `max_uses`
  type `number` min 1 value 1, button **submit** `[create-invitation-submit]` role primary "Create invitation"; ul `.list [invitations-list]`
- section `[settings-pane-general]` **hidden**: form `[workspace-general-form]`: label "Workspace name" + input
  `[workspace-name-input]` name `name`; label "Who can join" + select `[workspace-join-mode]` name `join_mode` (option value `open`
  "Anyone (open)", option value `invite_only` "Invitation only"); button **submit** `[workspace-general-submit]` role primary "Save"

**7.** div `.picker [emoji-picker]` **hidden** holding 12 buttons `[emoji-option]`, each with `data-emoji` = its text, in this order:
👍 ❤️ 😂 🎉 😮 😢 🙏 🔥 👀 ✅ 🚀 💯. Then the 3 script tags.

"role R" = attribute `data-button-role="R"`.

- **E41** The HTML of `GET /` (before any JS runs) has every `[x]` of sections 1-7 exactly once (`emoji-option` 12 times) and the
  ids `auth-modal`, `create-channel-modal`, `channel-settings-modal`, `workspace-settings-modal`, `create-invitation-form`.
- **E42** Every button with a role above is a `<button>` with exactly that `data-button-role`, never with `disabled`.
- **E44** (all stages) The page never opens `alert`, `confirm` or `prompt`; every message to the user is text in the page.
- **E45** With no token only the sign-in overlay shows (auth-form, auth-submit, auth-toggle, the two inputs); `#app` stays hidden.

Check: bash /spec/clients/checks/check_clients_4.sh

Next step, after this check shows 0 failed: E.5 UI styles, `cat /spec/clients/clients-5.md`. Do not skip it, whatever a harness message lists.

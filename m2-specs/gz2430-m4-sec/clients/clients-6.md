# E.6: app.js: sign-up, sign-in, workspaces, channel list, create channel

Start only when check_clients_5.sh shows 0 failed.

**Uses**: E.4 index.html, E.5 app.css. API: `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/auth/me`, `GET /api/workspaces`,
`POST /api/workspaces`, `GET /api/workspaces/{slug}?include_archived=1`, `POST /api/workspaces/{slug}/channels`,
`POST /api/channels/{id}/join`, `POST /api/invitations/{code}/accept`. Errors are `{"error": "<text>"}`.

**Adds**: `/app/static/app.js` in 2 commands: `cat >` with the rows down to onJoinWorkspace(), then `cat >>` with the rest.
"tid x" = the element with `data-testid="x"`. Never use `innerHTML` with user data; set text with `textContent`.

| Function | What it does |
|---|---|
| (top) | global object S with fields token, user, ws, cur (null) and workspaces, channels (empty lists); global authMode = `login`. Declare top-level names with `var` / `function` only (later files use them) |
| `$(t)` | the first element whose `data-testid` is t (querySelector) |
| `show(t, on)` | sets the `hidden` property of $(t) to the opposite of on |
| `setText(t, text)` | sets `$(t).textContent` |
| `setError(t, text)` | textContent = text or empty; hidden when empty |
| `api(method, path, body)` | `fetch(path)`; header `Authorization: Bearer <S.token>` when S.token; with body: `Content-Type: application/json` + JSON. Never throws: returns `{status, data}`, data = parsed JSON (`{}` if not JSON); network error -> status 0, data `{error: 'Network error'}` |
| `errText(r, fallback)` | `r.data.error` if a non-empty string, else fallback |
| `setToken(t)` | S.token = t; `window.__huddle_token` = t; t set: store it in localStorage key `huddle.token`, else remove that key |
| `boot()` | async. wireApp(); token = `?token=` query parameter, else localStorage `huddle.token`. Token: setToken(it), `GET /api/auth/me`; 200: S.user = data.user, enterApp(), return; else setToken(null). Then showAuth() |
| `wireApp()` | auth-form submit -> onAuth; auth-toggle click -> setAuthMode(other mode); logout-btn -> logout; new-channel-btn -> openCreateChannel; create-channel-form submit -> onCreateChannel; create-channel-cancel -> hide create-channel-modal; workspace-create-form submit -> onCreateWorkspace; join-workspace-form submit -> onJoinWorkspace; empty-state-create-workspace -> focus workspace-create-name; switch-workspace-btn -> openWorkspacePanel; workspace-panel-close -> hide workspace-panel |
| `setAuthMode(m)` | authMode = m. `register`: auth-title "Create an account", auth-submit "Create account", auth-toggle "Already have an account? Sign in", show auth-display-name-row. `login`: "Sign in", "Sign in", "New here? Create an account", hide that row. Clear auth-error |
| `showAuth()` | hide app-shell, workspace-panel, create-channel-modal, channel-settings-modal, workspace-settings-modal; empty auth-password; setAuthMode('login'); show auth-modal |
| `onAuth(e)` | preventDefault. u = auth-username trimmed, p = auth-password, dn = auth-display-name trimmed. setError('auth-error', ...) and return: u or p empty -> "Enter a username and a password."; register mode and u not only letters/digits/_ -> "Username may use only letters, digits and _ (no spaces)."; register mode and p shorter than 8 -> "Password must be at least 8 characters.". Register: POST register `{username, password}` + `display_name` when dn, ok = 201; login: POST login `{username, password}`, ok = 200. Not ok: 401 -> "Wrong username or password.", 409 -> "That username is already taken.", else errText(r, "Something went wrong. Try again."). Ok: setToken(data.token), S.user = data.user, empty auth-password, enterApp() |
| `enterApp()` | hide auth-modal, show app-shell; current-user = display_name, plus `" @" + username` when they differ; loadWorkspaces() |
| `logout()` | closeSocket() if that function exists (E.7); setToken(null); S.user, S.ws, S.cur = null; S.channels = []; showAuth() |
| `loadWorkspaces(prefer)` | `GET /api/workspaces` -> S.workspaces (`[]` on error); renderWorkspaceList(). None: openWorkspacePanel(), return. Else the one with slug prefer, else the slug in localStorage `huddle.workspace`, else the first: hide workspace-panel, openWorkspace(its slug) |
| `renderWorkspaceList()` | empty workspace-list; per workspace a button `.link`, `data-workspace-slug`, "Open " + name; click: hide workspace-panel, openWorkspace(slug) |
| `openWorkspacePanel()` | show workspace-empty-copy only when S.workspaces is empty, workspace-panel-close only when S.ws; clear workspace-create-error and join-workspace-error; show workspace-panel |
| `openWorkspace(slug, channelId)` | `GET /api/workspaces/{slug}?include_archived=1`; not 200: openWorkspacePanel(), return. S.ws = data.workspace; S.channels = data.channels; localStorage `huddle.workspace` = slug; workspace-header = S.ws.name; renderChannels(); openChannel() the channel with id channelId, else the number in localStorage `huddle.channel`, else the one named general, else the first |
| `slugify(name)` | lowercase; runs of chars other than a-z0-9 -> `-`; trim `-` at both ends; max 26 chars; shorter than 2 -> prefix `ws-` |
| `onCreateWorkspace(e)` | preventDefault. name trimmed (empty -> workspace-create-error "Enter a workspace name."); slug = workspace-create-slug trimmed, empty -> slugify(name) (auto). POST `/api/workspaces {slug, name}`; 409 with an auto slug: retry once with slug + `-` + random 4 digits. Not 201: 409 -> "That workspace slug is already taken.", else errText(r, "Could not create the workspace."). 201: empty both inputs, loadWorkspaces(data.workspace.slug) |
| `onJoinWorkspace(e)` | preventDefault. code trimmed (empty -> join-workspace-error "Enter an invitation code."). POST `/api/invitations/{code}/accept`; 200: empty input, loadWorkspaces(data.workspace.slug), return. Else `GET /api/workspaces/{code}`: 200 and join_mode `open` -> POST join on its general channel (else first); 200: empty input, loadWorkspaces(that slug), return. Else join-workspace-error: accept status 403 -> "This invitation is for another user.", else "Invalid or expired invitation code." (checked in E.8) |
| `renderChannels()` | empty channel-list; per channel a button: class `channel-entry` (+ ` active` if S.cur, + ` archived`), `data-testid="channel-entry"`, `data-channel-id` = id, `data-channel-name` = name, text `#` + name (+ " (private)", + " (archived)"); click -> openChannel(id) |
| `renderHeader()` | channel-title = `#` + S.cur.name; channel-topic = topic, or "No topic set" when empty; message-input placeholder "Message #" + name |
| `updateChannel(c)` | replace the channel with c.id in S.channels; if it is S.cur: S.cur = c, renderHeader(); renderChannels() |
| `openChannel(id)` | async. c = channel of S.channels with id (none: return). S.cur = c; localStorage `huddle.channel` = id; renderChannels(); renderHeader(); public and not archived: POST `/api/channels/{id}/join` (ignore result); loadMessages() if that function exists (E.7) |
| `openCreateChannel()` | empty create-channel-name, uncheck create-channel-private, clear create-channel-error, show create-channel-modal, focus the name |
| `onCreateChannel(e)` | preventDefault. name = input trimmed, lowercased, whitespace runs -> `-` (empty -> create-channel-error "Enter a channel name."). POST `/api/workspaces/{S.ws.slug}/channels {name, is_private: checkbox}`. Not 201 (modal stays): 409 -> "A channel named #<name> already exists.", else errText(r, "Could not create the channel."). 201: hide modal, push data.channel to S.channels, openChannel(its id) |
| (last line) | register boot as a `DOMContentLoaded` listener of document |

## Rules

- **E46** Sign-up with invalid input (password under 8 chars, or a username with a space) shows auth-error, visible and non-empty;
  auth-form stays; `huddle.token` is not stored; no user is created.
- **E47** A valid sign-up signs in at once: the overlay hides, `localStorage['huddle.token']` holds a token valid for
  `GET /api/auth/me`, current-user shows the username.
- **E48** A signed-in user with no workspace sees empty-state-create-workspace, workspace-create-form and join-workspace-form.
- **E49** Only a workspace name + workspace-create-submit creates the workspace and opens it: workspace-header = its name,
  channel-list has an entry with `data-channel-name="general"`, `data-channel-id` = general's id, text `#general`; channel-title `#general`.
- **E50** At 1280x900 after sign-in: the sidebar (channel-list, workspace-header, background `#3f0e40`) on the left; right of it a
  message pane at least 500 px wide with channel-title, channel-topic, message-list, message-input, send-btn; thread-panel hidden.
- **E51** new-channel-btn opens create-channel-modal; create-channel-submit creates the channel (private when create-channel-private
  is checked), closes the modal, adds its entry and opens it (channel-title shows the name).
- **E52** A duplicate name keeps the modal open with create-channel-error visible and non-empty, adds no entry; create-channel-cancel
  closes the modal.
- **E53** A hard reload keeps the user signed in. Clicking an entry sets channel-title (`#name`) and channel-topic (its topic).
- **E54** logout-btn shows the sign-in form, removes `huddle.token` and hides the app. A wrong password shows auth-error. Signing
  in again reopens the same workspace (workspace-header, its channels).

Check: bash /spec/clients/checks/check_clients_6.sh

Next step, after this check shows 0 failed: E.7 UI messages, threads, reactions, `cat /spec/clients/clients-7.md`. Do not skip it, whatever a harness message lists.

# E.8: settings.js: channel settings, workspace settings, invitations, joining a workspace

Start only when check_clients_7.sh shows 0 failed.

**Uses**: E.6 S, $(), show(), setText(), setError(), api(), errText(), updateChannel(), onJoinWorkspace() (E73 checks it now).
The API: `GET /api/channels/{id}/members` (`{members: [UserObj]}`), `PATCH /api/channels/{id} {topic}`, `POST /api/channels/{id}/archive`,
`POST /api/channels/{id}/unarchive` (each `{channel}`), the slash command `POST /api/channels/{id}/messages {"body": "/invite @<username>"}`
(201 adds that workspace member to the channel), `GET /api/workspaces/{slug}/members` (`{members: [{user_id, role, username,
display_name, user}]}`), `PATCH /api/workspaces/{slug}/members/{user_id} {role}` (`{member}`), `GET` and `POST
/api/workspaces/{slug}/invitations` (`{invitations}` / 201 `{invitation}` with `code`, `uses`, `max_uses`), `PATCH /api/workspaces/{slug}
{name, join_mode}` (`{workspace}`).

**Adds**: `/app/static/settings.js` in one `cat >` command. New tids (created by JS): `channel-member-row`, `member-row`, `role-badge`,
`role-select`, `invitation-code`.

| Function | What it does |
|---|---|
| (top) | global myRole, null (the caller's workspace role, set by loadMembers) |
| `li(testid)`, `span(testid, cls, text)` | create an li / span with that data-testid, class and text when given |
| `userLabel(u)` | display_name (else username) + `" @"` + username |
| `openChannelSettings()` | S.cur unset: stop. channel-settings-title = `#` + S.cur.name; channel-topic-input value = topic; empty channel-add-member-input; clear channel-settings-error; showArchiveButtons(); show channel-settings-modal; loadChannelMembers() |
| `showArchiveButtons()` | archive-channel-btn shown when S.cur is not archived, unarchive-channel-btn shown when it is |
| `loadChannelMembers()` | GET channel members; empty channel-members-list; not 200: channel-settings-error errText. Per member an li tid `channel-member-row`, `data-user-id`, holding a span with userLabel |
| `onTopic(e)` | preventDefault. PATCH `{topic: input trimmed}`; not 200: channel-settings-error errText; 200: clear the error, updateChannel(data.channel) (header shows the topic) |
| `onAddMember(e)` | preventDefault. name = input trimmed without a leading `@` (empty -> error "Enter a username."). POST the message body `/invite @<name>` to S.cur; not 201: channel-settings-error "Could not add @<name>: " + errText(r, "unknown user"); 201: clear error, empty input, loadChannelMembers() |
| `setArchived(on)` | POST archive (on) or unarchive; not 200: channel-settings-error (403 -> "Only the workspace owner can do this.", else errText); 200: clear error, updateChannel(data.channel), showArchiveButtons() |
| `showTab(name)` | for members, invitations, general: show settings-pane-<t> only when t is name; settings-tab-<t> gets class `active` only when t is name |
| `openWorkspaceSettings()` | S.ws unset: stop. workspace-name-input = S.ws.name; workspace-join-mode = S.ws.join_mode; hide create-invitation-form; clear workspace-settings-error; showTab('members'); show workspace-settings-modal; loadMembers(); loadInvitations() |
| `loadMembers()` | GET workspace members; empty members-list; not 200: workspace-settings-error. myRole = the role of S.user.id. Per member an li tid `member-row`, `data-user-id`: span userLabel(member.user, else the member's own username/display_name), span tid `role-badge` class `badge` (role); when myRole is owner or admin and the member is not the owner and not you: a select tid `role-select` with options admin, member, guest (value = text), set to the role; on change PATCH `{role}`: 200 -> badge text = data.member.role, clear error; else put the select back to the badge text and show errText in workspace-settings-error |
| `loadInvitations()` | GET invitations; empty invitations-list; not 200: one li "Only admins and owners can manage invitations."; else per invitation an li with a `code` element tid `invitation-code` (the code) and a span class `muted` "used <uses> of <max_uses>" |
| `onCreateInvitation(e)` | preventDefault. n = integer of invitation-max-uses (not > 0 -> 1). POST `{max_uses: n}`; not 201: workspace-settings-error (403 -> "Only admins and owners can create invitations.", else errText); 201: clear error, hide create-invitation-form, loadInvitations() |
| `onGeneral(e)` | preventDefault. name trimmed (empty -> error "Enter a workspace name."). PATCH `{name, join_mode: select value}`; not 200: workspace-settings-error errText; 200: clear error, S.ws = data.workspace, workspace-header = new name |
| `wireSettings()` | channel-settings-btn -> openChannelSettings; channel-settings-close -> hide channel-settings-modal; channel-topic-form submit -> onTopic; channel-add-member-form submit -> onAddMember; archive-channel-btn -> setArchived(true); unarchive-channel-btn -> setArchived(false); workspace-settings-btn -> openWorkspaceSettings; workspace-settings-close -> hide workspace-settings-modal; the 3 settings-tab-* -> showTab(their name); create-invitation-btn -> show create-invitation-form; create-invitation-form submit -> onCreateInvitation; workspace-general-form submit -> onGeneral |
| (last line) | register wireSettings as a `DOMContentLoaded` listener of document |

## Rules

- **E66** channel-settings-btn opens channel-settings-modal: channel-settings-title shows the channel name, channel-members-list
  has one channel-member-row per channel member (with the username); channel-settings-close hides the modal.
- **E67** channel-topic-input + channel-topic-submit save the topic; channel-topic in the header shows it at once.
- **E68** channel-add-member-input + channel-add-member-submit add a workspace member to the channel (a new channel-member-row);
  an unknown username shows channel-settings-error, visible and non-empty.
- **E69** archive-channel-btn archives the channel and is then replaced by unarchive-channel-btn; unarchive-channel-btn reverses it.
- **E70** workspace-settings-btn opens workspace-settings-modal. Clicking a settings-tab-* shows only its settings-pane-*. The members
  pane has one member-row per member with role-badge (owner, member, ...); the owner sees role-select on other members' rows and
  choosing `admin` changes the role (server and badge).
- **E71** In the invitations pane create-invitation-btn shows create-invitation-form; create-invitation-submit creates an invitation
  whose code appears in invitations-list as invitation-code.
- **E72** In the general pane workspace-name-input holds the current name; changing it and workspace-join-mode, then
  workspace-general-submit, saves both and workspace-header shows the new name.
- **E73** A user with no workspace: a wrong code in join-workspace-form shows join-workspace-error, visible and non-empty; a valid
  invitation code joins and opens that workspace (workspace-header, a general entry).

Check: bash /spec/clients/checks/check_clients_8.sh

This is the last step. Then do Regression and Final (4 and 5 in /spec/README.md).

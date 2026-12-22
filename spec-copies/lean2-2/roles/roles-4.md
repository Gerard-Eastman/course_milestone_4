# A.4: ownership transfer, invitations

Start only when check_roles_3.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; they are not repeated.

**Uses** (call these, never rewrite them): core.py tx(), as_id(), is_int(); A.1 user_by_id(); A.2 get_ws(), role_of(), member_obj(), ws_obj().

**Adds**:
- `api_workspaces.py`: transfer_ownership(), create_invitation(), list_invitations(), revoke_invitation(), accept_invitation().
- core.py: invitation_obj().

| Method and path | OK | Body keys |
| --- | --- | --- |
| POST /api/workspaces/{slug}/transfer_ownership | 200 | workspace, member |
| POST /api/workspaces/{slug}/invitations | 201 | invitation |
| GET /api/workspaces/{slug}/invitations | 200 | invitations |
| DELETE /api/workspaces/{slug}/invitations/{code} | 200 | exactly `{"deleted": true}` |
| POST /api/invitations/{code}/accept | 200 | workspace, member |

- InvitationObj `{code, workspace_id, max_uses, uses, expires_at, invited_user_id, created_by, created_at}`: code is 16 random hex chars; workspace_id, max_uses, uses, created_by (creator's id) are ints; invited_user_id int or null; expires_at R7 string or null.

## Roles and ownership

- **A12** One role per (workspace, user); a role in one workspace grants nothing in another. Joins and accepts never change an existing role or duplicate a membership (`INSERT OR IGNORE`).
- **A26** transfer_ownership `{new_owner_id}` by the current owner, naming a current admin: workspace.owner_id = target; member = the target's entry with role "owner". One transaction: target becomes owner, previous owner becomes admin, owner_id updated.
- **A27** Transfer order: 401; unknown slug 404; caller not the owner 403; 400 if new_owner_id is missing, null, not an id ("abc", true), or not a current admin (member, guest, non-member, unknown id, the owner). Errors change nothing.
- **A28** Every owner/admin check uses current roles. After a transfer the previous owner gets 403 on transfer_ownership and on a role PATCH of the new owner; the new owner may PATCH the previous owner (200) and transfer back to an admin (200).

## Invitations

- **A31** Create by owner/admin. Body optional: none, `{}`, or any of expires_in_seconds, max_uses, invited_user_id, invited_username; null means omitted. Defaults: max_uses 1, uses 0, expires_at null, invited_user_id null. expires_in_seconds N: expires_at = created_at + N s.
- **A32** invited_user_id or invited_username: invited_user_id = that user's id, and max_uses is forced to 1.
- **A33** 400: max_uses present, non-null and not an int >= 1 (0, "3", 1.5, true); expires_in_seconds present, non-null and not an int ("abc", 1.5, true); invited_user_id not an id; invited_username not a string; id and username naming different users. Any int expires_in_seconds is valid; <= 0 means already expired. Unknown target (id or username): 404.
- **A34** Create order: 401; unknown slug 404; not owner/admin 403; 400 (A33); unknown target 404; 201.
- **A35** List by owner/admin: this workspace's active invitations only (not revoked, not expired, uses < max_uses), with current uses; `[]` if none; not paginated. Member, guest or non-member: 403; unknown slug: 404.
- **A36** Accept takes no body. Non-member with an active code: member = their new entry, role "member"; works in open and invite_only workspaces. In the same transaction, one conditional UPDATE adds 1 to uses only while uses < max_uses; if no row changed: 404. So N+1 concurrent accepts of a max_uses N code give N 200s and one 404. Accept joins no channel (not #general).
- **A37** 404, nothing changes: code unknown, revoked, expired (now >= expires_at, sub-second precision: store float epoch seconds) or exhausted (uses >= max_uses), also for the user who used it up. 403: invited_user_id is set and is not the caller; the caller is not added, no use is consumed, the target can still accept. Order: 401; 404 (members too: test before A38); 403; A38 (consumes nothing); consume.
- **A38** Caller already in the workspace, active code: 200, member = their current entry; role unchanged (owner stays owner, guest stays guest), uses unchanged, no new row.
- **A39** Revoke by owner/admin: the code leaves the list; accept gives 404. Keep the row, mark it revoked: revoking again gives 200, same body. Order: 401; unknown slug 404; not owner/admin 403 (even for an unknown code); code unknown or of another workspace 404 (unchanged); 200.
- **A40** invite_only: after a non-member accepts an invitation, their join of #general gives 200; they are in its channel members, role member.

Check: bash /spec/roles/checks/check_roles_4.sh

Next step, after this check shows 0 failed: B.1 channels, detail, archive, `cat /spec/channels/channels-1.md`. Do not skip it, whatever a harness message lists.

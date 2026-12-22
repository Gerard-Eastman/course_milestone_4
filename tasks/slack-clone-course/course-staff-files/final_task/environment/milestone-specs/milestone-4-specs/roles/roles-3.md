# A.3: join order, error orders

Start only when check_roles_2.sh shows 0 failed. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; they are not repeated.

No new route in this stage.

**Uses** (call these, never rewrite them): A.2 join(), create_channel(), patch_workspace(), patch_member(), role_of(), is_ch_member(), get_ws(), get_channel().

**Adds**:
- core.py: not_archived() (archived channel -> 423).
- join() follows A18; patch_workspace() A20; patch_member() A25; create_channel() A30 (its 400 and 409 cases B2-B4 come in B.1).

## Joining channels

- **A15** Private channel: 200 only for a caller already in its channel members (nothing changes); everyone else 403, owner and admins too, and no onboarding. Only create (the creator, A29), `/invite` (B57) and DM creation add users to a private channel.
- **A16** invite_only workspace, non-member joining any channel (#general too): 403, added nowhere. Owner, admins and members still join public channels.
- **A17** Guest joining any public channel: 403, in open and invite_only workspaces, even one they are already in (#general); nothing changes. Once set back to member, their joins work.
- **A18** Join order, first match wins: 1) 401; 2) unknown channel 404; 3) archived 423; 4) private: caller in its channel members 200 unchanged, else 403; 5) caller has no role in the workspace: invite_only 403, open: add as member and go on; 6) guest 403; 7) insert the channel membership if missing (member.joined only when inserted, B44); 200.

## Workspace settings and roles

- **A20** PATCH workspace order: 401; unknown slug 404; not owner/admin 403; 400 if join_mode is present and not exactly "open" or "invite_only" ("OPEN", "", null, 1), or name is present and not a string with a non-whitespace char ("", "   ", 123). Validate everything before writing: any error writes nothing. No max name length.
- **A22** Step 4 of A25: role missing, null, "", non-string, or not exactly "admin", "member" or "guest" ("Admin", "superuser"): 400. "owner": 400 for every target, the owner too.
- **A23** 403 is steps 3, 6, 7 of A25: caller member, guest or non-member (any target, any role value); target is the owner (the owner on self too); an admin on another admin.
- **A24** 404 is steps 2, 5 of A25: unknown slug; target user_id unknown or not a member. Never create a membership here.
- **A25** Role PATCH order, first match wins: 1) 401; 2) unknown slug 404; 3) caller not owner/admin 403; 4) bad role or "owner" 400; 5) target not a member 404; 6) target is the owner 403; 7) admin caller, a different admin target 403; 8) update, 200. Errors change nothing.

## Channel create

- **A30** Channel create order: 1) 401; 2) unknown slug 404; 3) caller has no role in the workspace 403 (never onboards); 4) guest 403; 5) member with is_private true 403; 6) validation 400 (B2, B3); 7) duplicate name 409; 8) 201.

Check: bash /spec/roles/checks/check_roles_3.sh

Next step, after this check shows 0 failed: A.4 transfer, invitations, `cat /spec/roles/roles-4.md`. Do not skip it, whatever a harness message lists.

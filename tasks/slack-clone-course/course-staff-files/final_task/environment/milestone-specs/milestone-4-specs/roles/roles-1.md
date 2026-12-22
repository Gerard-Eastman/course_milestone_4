# A.1: auth (A1-A5)

Builds on the foundation. R1-R11 and M0 in /spec/foundation.md apply to every endpoint here; they are not repeated.

check_roles_1 also tests M0-1..M0-4 (foundation.md).

**Uses** (call these, never rewrite them): core.py db(), tx(), fail(), parse_body(), now(); server.py mw() (it sets `request["user"]`).

**Adds**:
- `api_auth.py`: register(), login(), me().
- core.py: user_obj() (UserObj, R10), user_by_id().

| Method and path | OK | Body keys |
| --- | --- | --- |
| POST /api/auth/register | 201 | user, token |
| POST /api/auth/login | 200 | user, token |
| GET /api/auth/me | 200 | user |

## Auth

- **A1** Register body `{username, password, display_name?}`. token: string of >= 16 chars, valid on every node. An `email` key is ignored.
- **A2** username must fully match `^[A-Za-z0-9_]{1,64}$` as sent (no trimming or lowercasing; unique case-sensitively), else 400 (e.g. `-`, `.`, leading space, 65 chars, non-string). password: a string of >= 8 chars, else 400 ("short77", "", missing, non-string).
- **A3** Existing username: 409 on any node, any password; the account is unchanged.
- **A4** Login returns the registered user and a new token (>= 16 chars, valid on every node); older tokens stay valid. Missing or non-string field, or non-JSON body: 400. Wrong password, unknown username or "" password: 401, no `token` key.
- **A5** Me returns the token owner's UserObj, the same on every node.

Check: bash /spec/roles/checks/check_roles_1.sh

Next step, after this check shows 0 failed: A.2 workspaces, roles, join, channel create, `cat /spec/roles/roles-2.md`. Do not skip it, whatever a harness message lists.

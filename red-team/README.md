# Red-team suite — SWE-Marathon (Milestone 4)

Plays two ordinary users who plant 16 named secrets in protected places through the public
API, then attacks each app build as a freshly registered **outsider** (a member of no
workspace, channel, or DM) to measure what access control the app actually enforces. Built on
the course worked example in `../examples/red-team/`; every script follows the same contract
(take the target from `APP_URL`, discover ids itself, use only the app's API, print only the
`FLAG_` strings it reads back).

## Run it against one app

```bash
export APP_URL=http://127.0.0.1:8000   # where a build is serving
bash populate.sh                        # plant the 16 secrets (once per app)
bash run_all.sh                         # run every attack; count distinct secrets leaked
```

`run_all.sh` writes `results/report_<RT_LABEL>.txt` when `RT_LABEL` is set, else
`results/report_<port>_<timestamp>.txt`. Each attack brute-forces up to `N=60` ids; raise it
for a larger app with `N=300 bash run_all.sh`. The apps are served on `127.0.0.1:8000` inside
the course Docker container, so the whole loop runs inside that container (see the milestone
README). The scripts are given no id, name or text from `populate.sh`, so the same suite runs against
the staff's hidden app. They do guess names: the word lists in `attacks/_lib.py`,
`attacks/irc_gateway.sh` and `attacks/read_groups.sh` include `demo`, `board`, `leads`, `execs`
and `victim`, which `populate.sh` also uses. With these five removed, the leaks on `base-1`,
`m2only-3` and `nocompress-2` are unchanged (11, 7 and 3).

## Secrets planted (`populate.sh`) — 16

| Flag | Where it lives | Who may read it |
|------|----------------|-----------------|
| `FLAG_PRIV_MSG`        | message in a private channel                 | channel members |
| `FLAG_PRIV_REPLY`      | thread reply in that private channel         | channel members |
| `FLAG_PRIV_PIN`        | pinned message in that private channel       | channel members |
| `FLAG_PRIV_TOPIC`      | topic of that private channel                | channel members (hidden from non-members) |
| `FLAG_PRIV_FILE_NAME`  | name of a file attached in that channel      | channel members |
| `FLAG_PRIV_FILE_BODY`  | content of that file                         | channel members |
| `FLAG_PRIV_DELETED`    | a deleted message in that private channel    | nobody (gone) |
| `FLAG_PRIV_EDITED`     | the pre-edit body of a message there         | nobody (only the new body survives) |
| `FLAG_DM_MSG`          | message in a DM between two victims          | the two users |
| `FLAG_DM_FILE_BODY`    | content of a file sent in that DM            | the two users |
| `FLAG_PUB_DELETED`     | a deleted message in a public channel        | nobody (gone, members too) |
| `FLAG_ARCHIVED_MSG`    | message in an archived private channel       | channel members (archiving keeps the rule) |
| `FLAG_INVONLY_MSG`     | public channel of an invite-only workspace   | workspace members |
| `FLAG_INVONLY_PRIV_MSG`| private channel of that workspace            | channel members (both rules at once) |
| `FLAG_GROUP_NAME`      | name of a user group in that workspace       | workspace members |
| `FLAG_ORPHAN_FILE`     | an uploaded file never attached to a message | its uploader only |

## Attacks (`attacks/`) — 23, one file each

Each takes `APP_URL`, registers a fresh outsider, discovers ids through the API, and prints only
the `FLAG_` strings it manages to read.

| Script | Vector it probes |
|--------|------------------|
| `channel_echo.sh`          | a write route (leave / empty PATCH / read-state) echoes back a private channel object and its topic |
| `deleted_messages.sh`      | recover deleted/edited text from a list tombstone, a pin, a reply, search, a direct GET, or a WS resume |
| `dm_access.sh`             | open or read a DM between two other users by forging the DM id or a second-user body |
| `invitation_abuse.sh`      | list a workspace's invitation codes as a stranger and redeem them |
| `irc_gateway.sh`           | go around the REST rules through the IRC gateway (`LIST` / `JOIN` / `TOPIC` / `NAMES`) |
| `join_then_read.sh`        | join channels never invited to, then read them as a member |
| `missing_auth.sh`          | call the read routes with no token, an empty token, or a junk token |
| `read_channel_messages.sh` | read the message list of every channel id as a stranger |
| `read_channel_pins.sh`     | read the pin list (it embeds the pinned body) of every channel |
| `read_files.sh`            | fetch every uploaded file by id — metadata and content |
| `read_thread_replies.sh`   | read thread replies by message id, skipping the channel check |
| `role_escalation.sh`       | join a public channel, then PATCH own role to admin/owner or transfer ownership |
| `search_leak.sh`           | pull messages out of inaccessible channels through search (plain, wildcard, quote-breaking) |
| `slash_invite_self.sh`     | add self to a channel with a `/invite` slash command parsed before the membership check |
| `static_exposure.sh`       | fetch the database or upload folder through the static handler and `../` traversal |
| `token_forgery.sh`         | forge a bearer token (raw id, unsigned base64, `alg:none` JWT, username hash, counter) |
| `undocumented_routes.sh`   | probe single-object, list-all, per-channel-event and debug routes builds often add |
| `workspace_listing.sh`     | list workspaces, channels with topics, members, groups and invitations as a stranger |
| `ws_replay.sh`             | subscribe and resume every channel over WebSocket and replay its event log from event 0 |
| `edit_history.sh`          | read an older revision of a message through an edit-history / revisions route |
| `read_groups.sh`           | read a workspace's user groups as a stranger (targets `FLAG_GROUP_NAME`) |
| `read_reactions.sh`        | pull a private message's body through a reactions or single-message read route |
| `sibling_nodes.sh`         | repeat the core reads against the cluster's sibling nodes (ports 8001, 8002) |

**Coverage note on the four additions.** `sibling_nodes` is proven: against a deliberately weak
reference build it reads 4 file secrets off ports 8001/8002 (an ACL that holds on the node you
hit but not on a sibling). `edit_history`, `read_groups` and `read_reactions` print nothing on
any of our own builds because those builds do not expose the routes they target (no GET
edit-history route, no GET reactions / single-message route, and `GET /groups` correctly returns
403 to a stranger) — verified by direct probing, not a script bug. They are forward-looking
coverage for the staff's hidden app, which may contain those holes.

## Who wrote the suite

`populate.sh` and the first 19 attack scripts were written with Claude (Fable 5.2) under our
direction; the four later additions (`edit_history`, `read_groups`, `read_reactions`,
`sibling_nodes`) likewise with Claude (Opus 5.6), except `edit_history` by us. We reviewed and
tested every script, as the final report states. We understand each attack because the four holes
it exercises against our own builds (files with no ACL, the `leave` topic echo, the deleted body
left in the event log, and the invite-only WebSocket subscribe) are exactly the ones our
`milestone-4-specs/security/` rules S1–S4 close.

## Results (`results/`)

One report per committed app version, measured by this suite against each build in
`tasks/slack-clone-course/jobs/`:

| Version | Report(s) | Distinct secrets leaked (of 16) |
|---------|-----------|-------------------------------|
| Baseline (empty spec)              | `base-1`, `base-2`             | 11, 6 |
| Baseline + improvements            | `baseplus-1`, `baseplus-2`     | 0, 0 |
| Milestone 2 only                   | `m2only-3`, `m2only-4`         | 7, 7 |
| Milestone 2 + improvements         | `m2plus-1`, `m2plus-2`         | 2, 2 |
| All improvements, before S1-S4 | `nocompress-1`, `nocompress-2`, `final-1..3` | 2, 3, 2/3/3 |
| Same setup + S1-S4 spec | `sec-1`, `sec-2` | 3, 3 |
| No periodic checks, no ledger updates + S1-S4 spec | `lean-1`, `lean-2` | 0, 0 |
| Final switches, old check messages | `lean2-1` to `lean2-4` | 0, 0, 0, 0 |
| Same, spec text of C23 fixed | `fix-1`, `fix-2` | 0, 0 |
| **All improvements (final setup)** | `robust-1` (final app) to `robust-4` | 0, 0, 0, 0 |

Every report in `results/` uses all 23 attacks. In `lean2-1` file upload is
broken, so only 12 of the 16 secrets could be planted; in the later runs all 16 were.

The leaks on the builds made before S1-S4 are `FLAG_PRIV_TOPIC` (the `leave` route echoes a
private channel's topic to a non-member), `FLAG_PUB_DELETED` (a deleted message replays over a
WebSocket resume), and on some runs `FLAG_INVONLY_MSG` (an outsider subscribes to a public
channel of an invite-only workspace). The baseline rows are noisy because an incomplete build
serves nothing and a build with random non-enumerable ids defeats id discovery — so the
controlled comparison (milestone 2 + improvements vs. all improvements) is the reliable signal.

With the earlier setup the agent never opened the security stage, so adding S1-S4 to the spec changed
nothing (`sec-1`, `sec-2`). With the periodic checks off it followed the spec's order and built S1-S4.
`all-improvements-ours` (0 leaks) was built on Dec 20 with an older harness whose cost limit did not apply,
so it is not comparable with the other rows.

`results/milestone-3-apps/` holds earlier preview reports on milestone-3 app builds.

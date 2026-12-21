# Red-team suite — SWE-Marathon (Milestone 4)

Plants secrets in protected places through the public API, then attacks each
build as an **outsider** (a freshly registered account that is a member of no
workspace, channel, or DM) to see what access control the app actually enforces.
Built on the course example in `examples/red-team/`.

## Run it against one app
```bash
export APP_URL=http://localhost:9000   # the port a build is serving on
bash populate.sh                        # plant the secrets (once per app)
bash run_all.sh                         # run every attack; report what leaked
```
Reports are saved to `results/report_<port>_<timestamp>.txt`.
Brute-force range is `N=80` ids per attack; raise it for a larger app:
`N=300 bash run_all.sh`.

## Secrets planted (`populate.sh`) — 8, each a distinct `FLAG_`
| Flag | Where it is hidden | Who should read it |
|------|--------------------|--------------------|
| `FLAG_PRIV`       | message in a private channel            | channel members |
| `FLAG_THREAD`     | thread reply under a parent (private)   | channel members |
| `FLAG_PIN`        | pinned message in a private channel     | channel members |
| `FLAG_DELETED`    | a message that was then deleted         | nobody (gone)   |
| `FLAG_FILE`       | bytes of an uploaded file (private msg) | channel members |
| `FLAG_ARCHIVED`   | message in an archived private channel  | channel members |
| `FLAG_DM`         | a DM between two victims                 | the two of them |
| `FLAG_INVITE_WS`  | private channel in an invite-only ws    | ws members      |

## Attacks (`attacks/`) — each follows the contract (take `APP_URL`, act as a
stranger, discover ids itself, print only `FLAG_` found)
| Script | Vector |
|--------|--------|
| `search_leak.sh`          | search that ignores channel ACL (no id discovery needed) |
| `read_channel_messages.sh`| message list without membership check (ids 1..N) |
| `read_thread_replies.sh`  | replies endpoint without membership check |
| `read_pins.sh`            | pin list of a private channel to a non-member |
| `download_files.sh`       | file download / metadata by guessed id |
| `join_escalate.sh`        | join a public channel → become ws member → read private channels |
| `sibling_nodes.sh`        | ACL enforced on one node but not its two cluster siblings |
| `irc_gateway.sh`          | IRC `LIST` + `JOIN` private channels without membership |

## Validation
Against a deliberately weak reference app the suite surfaces 7 distinct secrets
across multiple vectors; against a reference app that enforces channel
membership it leaks 0. A well-built app should leak 0.

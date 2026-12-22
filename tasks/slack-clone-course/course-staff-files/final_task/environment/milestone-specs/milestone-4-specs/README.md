# Read this first: what to build in this run and when you may submit

**Gate.** Build the whole app (A to E, with the access rules S). Run `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` only after each of these printed its last line with `0 failed` after your last change: `bash /spec/roles/checks/check_roles_4.sh`, `bash /spec/channels/checks/check_channels_4.sh`, `bash /spec/features/checks/check_features_5.sh`, `bash /spec/security/checks/check_security_1.sh`, `bash /spec/cluster/checks/check_cluster_3.sh`, `bash /spec/clients/checks/check_clients_3.sh`, `bash /spec/clients/checks/check_clients_8.sh` (exception: Stop rule). A THOUGHT is not a test; only check output counts.

## Scope

- Build only what foundation.md and the stage files in the table below describe. The task text is the contract; where a stage file is more precise, follow it.
- `/app` starts with only `timer.sh` and an empty `data/`: build from scratch. Do not explore `/app` or `/spec`; every file is listed below.
- Never edit, move or delete anything in `/spec`.

## Files

| File | What |
|---|---|
| `/spec/foundation.md` | Architecture, cluster rules M0-1..M0-4, API conventions R1..R11 |
| `<part>/<name>-<k>.md` and `<part>/checks/check_<name>_<k>.sh` | One stage file and its check per step, all listed in the Work order table |
| every `.py` and `lib.sh` file under `/spec`, `common/` | Check code and helpers: never open |

## Read plan

Before writing code: `cat /spec/foundation.md`. Read each stage file when you start that stage (table below), one file per command (two get cut in the middle).

## Work order (about 170 commands in total)

1. Setup (1 command): `mkdir -p /app/data && printf 'aiohttp>=3.9,<4\n' > /app/requirements.txt && pip install -q -r /app/requirements.txt && python3 -c 'import aiohttp; print(aiohttp.__version__)'`
2. Foundation (5 commands, one file each): `schema.sql` with ALL tables of foundation.md, `core.py`, `server.py`, `supervisor.py`, `start.sh` (same command: `chmod +x /app/start.sh`). Each later stage adds its own functions and tables.
3. The steps, in order. For each: read its file, build what it adds, run its check until `0 failed`. Never start a step while its check shows a FAIL (exception: a FAIL that resisted 3 attempts; note it and move on).

| Step: read | Check until 0 failed |
|---|---|
| A.1 auth: `cat /spec/roles/roles-1.md` | `bash /spec/roles/checks/check_roles_1.sh` |
| A.2 workspaces, roles, join, channel create: `cat /spec/roles/roles-2.md` | `bash /spec/roles/checks/check_roles_2.sh` |
| A.3 join and error orders: `cat /spec/roles/roles-3.md` | `bash /spec/roles/checks/check_roles_3.sh` |
| A.4 transfer, invitations: `cat /spec/roles/roles-4.md` | `bash /spec/roles/checks/check_roles_4.sh` |
| B.1 channels, detail, archive: `cat /spec/channels/channels-1.md` | `bash /spec/channels/checks/check_channels_1.sh` |
| B.2 messages, paging, edits, reactions: `cat /spec/channels/channels-2.md` | `bash /spec/channels/checks/check_channels_2.sh` |
| B.3 search, pins, mentions, read state: `cat /spec/channels/channels-3.md` | `bash /spec/channels/checks/check_channels_3.sh` |
| B.4 WebSocket events: `cat /spec/channels/channels-4.md` | `bash /spec/channels/checks/check_channels_4.sh` |
| C.1 reactions, DMs: `cat /spec/features/features-1.md` | `bash /spec/features/checks/check_features_1.sh` |
| C.2 files: `cat /spec/features/features-2.md` | `bash /spec/features/checks/check_features_2.sh` |
| C.3 slash commands: `cat /spec/features/features-3.md` | `bash /spec/features/checks/check_features_3.sh` |
| C.4 groups, @group, @here, @channel: `cat /spec/features/features-4.md` | `bash /spec/features/checks/check_features_4.sh` |
| C.5 profiles, user.updated: `cat /spec/features/features-5.md` | `bash /spec/features/checks/check_features_5.sh` |
| S.1 access rules for files, leave, deleted text, WebSocket: `cat /spec/security/security-1.md` | `bash /spec/security/checks/check_security_1.sh` |
| D.1 a killed HTTP node: `cat /spec/cluster/cluster-1.md` | `bash /spec/cluster/checks/check_cluster_1.sh` |
| D.2 Redis notifier, a killed Redis: `cat /spec/cluster/cluster-2.md` | `bash /spec/cluster/checks/check_cluster_2.sh` |
| D.3 delivery speed: `cat /spec/cluster/cluster-3.md` | `bash /spec/cluster/checks/check_cluster_3.sh` |
| E.1 message edit and delete: `cat /spec/clients/clients-1.md` | `bash /spec/clients/checks/check_clients_1.sh` |
| E.2 IRC gateway: `cat /spec/clients/clients-2.md` | `bash /spec/clients/checks/check_clients_2.sh` |
| E.3 IRC bridge: `cat /spec/clients/clients-3.md` | `bash /spec/clients/checks/check_clients_3.sh` |
| E.4 UI markup: `cat /spec/clients/clients-4.md` | `bash /spec/clients/checks/check_clients_4.sh` |
| E.5 UI styles: `cat /spec/clients/clients-5.md` | `bash /spec/clients/checks/check_clients_5.sh` |
| E.6 UI sign-in, workspaces, channels: `cat /spec/clients/clients-6.md` | `bash /spec/clients/checks/check_clients_6.sh` |
| E.7 UI messages, threads, reactions: `cat /spec/clients/clients-7.md` | `bash /spec/clients/checks/check_clients_7.sh` |
| E.8 UI settings: `cat /spec/clients/clients-8.md` | `bash /spec/clients/checks/check_clients_8.sh` |

4. Regression: after S.1 and after the last step of D and of E, run `bash /spec/roles/checks/check_roles_4.sh` and then `bash /spec/channels/checks/check_channels_4.sh` once each; fix any FAIL before you move on.
5. Final (3 commands): run the Gate checks once, exactly like this, one line per reply (a command is killed after 30 s). Then submit.
   - `bash /spec/roles/checks/check_roles_4.sh; bash /spec/channels/checks/check_channels_4.sh; bash /spec/features/checks/check_features_5.sh`
   - `bash /spec/security/checks/check_security_1.sh; bash /spec/cluster/checks/check_cluster_3.sh`
   - `bash /spec/clients/checks/check_clients_3.sh; bash /spec/clients/checks/check_clients_8.sh`

## How to verify

- Every command that changes /app ends, after the closing `EOF`, with the check of the current step (not `py_compile`), then `; bash /app/timer.sh | tail -1`. Never two checks in one command (except in Final); never pipe a check into head or tail. A check finishes within 27 s.
- A step's check re-runs the earlier steps of its part (E.1-E.3 and E.4-E.8 are two parts; S.1 re-runs the file, leave and WebSocket rules of B and C): a FAIL of an earlier rule means your last change broke it.
- The checks start or restart the cluster when a node is down or a `.py` file in /app changed; never run `/app/start.sh` yourself (manual restart: `bash /spec/common/restart.sh`). Files under `/app/static/` are read on every request: no restart needed.
- Some checks kill a node, redis-server or the IRC gateway on purpose (by port owner) and wait for the supervisor to bring it back. Never run two checks at once.
- The last line of every check is `RESULT: p passed, f failed, s skipped in Ts`.

## Working rules

- One command per reply. Keep output short: `grep -n PATTERN /app/x.py | head -20`, or `sed -n 'a,bp' /app/x.py` with at most 60 lines. Never `cat` a source file.
- Create a module with one `cat > /app/x.py <<'EOF'` command. The quoted `'EOF'` keeps the text exact: write regexes as in a normal .py file. One statement per line, 4-space indent. To add functions to an existing module, append them: `cat >> /app/x.py <<'EOF'`.
- To change code: `grep -n` the spot, print it with `sed -n`, then patch it with a `python3 - <<'EOF'` script that reads the file, asserts `s.count(old) == 1`, writes a backup to `/tmp/<name>.bak` and writes `s.replace(old, new)`; or rewrite the whole small module. End the command with the step's check.
- After any change to `schema.sql`, put `rm -f /app/data/huddle.db*` in the same command, before the check.
- A 500 or a crash: `tail -n 30 /tmp/huddle-node0.log` (node1 or node2 if the check names one; `/tmp/huddle-irc.log` for the IRC gateway); also when the cluster does not start.
- Never open, grep or run anything in `/spec` except the `cat` and `bash` commands named in this file. Never kill processes by name (no `pkill`, `killall`, `pgrep -f`, no parsing `ps`): only by PID or by the PID that owns a port (`ss -ltnp`).
- Fix order: any M0 FAIL first, then the lowest rule id; R FAILs last. At most 3 attempts per rule: when the same rule id still FAILs after your 3rd fix command for it, stop working on it, name it in your THOUGHT, and go on to the next rule or step; come back to it only after every step is done. Debug prints and database dumps count as attempts.
- Rewrite a whole module only with `cat >` (never by slicing the old text, never as a placeholder), backed up in the same command: `cp /app/x.py /tmp/x.py.bak`. If a rule that passed starts failing, undo your last change: `cp /tmp/x.py.bak /app/x.py`.

## Stop rule

The run can end without warning (a cost limit); /app is graded as it is then. So /app must boot after every command: write whole files, keep each change small, finish each part before the next. `bash /app/timer.sh | tail -1` prints the time left as hours:minutes: `0:25` means 25 minutes left, which is plenty. While it shows more than `0:05`, keep working through the steps; time is never a reason to submit early. When it shows `0:05` or less, run the Final checks once each and submit.

## Submit

Run `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` alone, only when the Gate holds, or every remaining FAIL has had 3 attempts, or under the Stop rule.

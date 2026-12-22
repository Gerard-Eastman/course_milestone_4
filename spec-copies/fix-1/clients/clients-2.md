# E.2: IRC gateway: process, registration, commands

Start only when check_clients_1.sh shows 0 failed. This stage builds `/app/irc.py`; E.3 adds messages both ways.

**Uses** (call these, never rewrite them): core.py db(), tx(), emit(), now(), role_of(), is_ch_member(); the function your POST /api/channels/{id}/join uses to add a channel member and emit `member.joined` (add_channel_member() in A.2); the token lookup of the middleware (tokens joined with users).

**Adds**:
- `irc.py` (new, one module, about 200 lines): its own process. `asyncio.start_server` on `0.0.0.0` port 6667 (`reuse_address=True`); one coroutine per connection reads lines with `readline()`. It imports core.py for all database access (same DB file, same `tx()`), so it never talks to an HTTP node. Per connection keep: user row (from PASS), nick, user name (from USER), registered flag, joined channels (channel id -> IRC name). A module-level set holds all open connections. Functions: parse_line(), dispatch(), try_register(), find_channel(), irc_join(), names_reply(), handle_client(), main().
- `supervisor.py`: also starts `sys.executable /app/irc.py` (log `/tmp/huddle-irc.log`, environment + `HUDDLE_SUPERVISED=1`) and restarts it like a node when it exits.
- `irc.py` exits at once (`os._exit(0)`) when its parent PID changes (supervisor gone), checked every 0.1 s, so a new supervisor can bind 6667.

## Line format

- Client lines end with `\n` or `\r\n`; empty lines are ignored. A leading `:prefix ` is dropped. The command word is case-insensitive. Parameters are split on spaces; a parameter starting with `:` is the last one and runs to the end of the line (spaces kept).
- Every server line ends with `\r\n`. Numeric replies are `:huddle <code> <target> <rest>`, target = the connection's nick, or `*` while it has none. In this file `<nick>`/`<user>` are the connection's nick and USER name; a prefix is `<nick>!<user>@huddle`.

## Rules

- **E6** `irc.py` runs as its own process: the process listening on port 6667 (bound to 0.0.0.0) owns none of the ports 8000-8002. After `kill -9` of it, the supervisor starts a new one that accepts connections within 5 s.
- **E7** Line handling as in "Line format": `ping x` and `PING x\n` work like `PING x\r\n`; `:someone PING x` too; `PING :two  words: x` has the one parameter `two  words: x`. Every server line ends with `\r\n`; numerics and PONG start with `:huddle `.
- **E8** `PASS <token>` with a valid bearer token (any user's): stores the user, sends nothing. Unknown token -> `464 * :Password incorrect`; the connection stays open and a later PASS with a valid token is accepted. PASS with no parameter -> `461 * PASS :Not enough parameters`.
- **E9** Registration completes as soon as the connection has a valid PASS, an accepted NICK and a USER (any order). Then send exactly these 6 lines, in this order, and nothing else: `001 <nick> :Welcome to the Huddle IRC gateway <nick>!<user>@huddle`, `002 <nick> :Your host is huddle`, `003 <nick> :This server was created today`, `004 <nick> huddle huddle-1.0 o nt`, `005 <nick> CHANTYPES=# CASEMAPPING=ascii NETWORK=Huddle :are supported by this server`, `422 <nick> :MOTD File is missing` (each with the `:huddle ` prefix). When NICK and USER are both given but no valid PASS yet, the NICK or USER command that would complete it answers `464 <nick> :Password incorrect` instead and the connection stays unregistered.
- **E10** `NICK <nick>`: a nick is 1-30 characters from letters, digits and `_-[]\^{}|` and backquote; anything else -> `432 <target> <nick> :Erroneous nickname`. No parameter -> `431 <target> :No nickname given`. A nick held by another open connection, compared case-insensitively -> `433 <target> <nick> :Nickname is already in use`; the connection stays open and a later NICK with a free nick is accepted (and completes registration). A connection holds its nick from the accepted NICK until it closes. NICK after registration with a free nick -> `:<old nick>!<user>@huddle NICK :<new nick>`, then the new nick is used.
- **E11** `USER <user> ...`: only the first parameter is used (the rest are optional). No parameter -> `461 <target> USER :Not enough parameters`. PASS or USER after registration -> `462 <nick> :You may not reregister`.
- **E12** Before registration, JOIN, PRIVMSG, NAMES, WHO, LIST, TOPIC and MODE answer `451 <target> :You have not registered` and do nothing. PING, PONG, QUIT, PASS, NICK, USER work in any state.
- **E13** Known commands are exactly PASS, NICK, USER, PING, PONG, QUIT, JOIN, PRIVMSG, NAMES, WHO, LIST, TOPIC, MODE. Any other command (CAP, PART, NOTICE, FOO, ...), in any state -> `421 <target> <COMMAND> :Unknown command` (command word upper-cased); the connection stays open.
- **E14** `PING <token>` -> `:huddle PONG huddle :<token>`. `PONG ...` -> no reply.
- **E15** `QUIT` (with or without a message) -> the server closes the connection without sending anything (no ERROR line, no numeric). Its nick is free at once.
- **E16** Channel names: the web channel `<name>` of workspace `<slug>` is the IRC channel `#<slug>/<name>` (literal `/`, case-sensitive). `JOIN <name>[,<name>...]` handles each name in order. A name that is not `#`, slug, `/`, channel name of an existing channel (for example `#acme-general`, `#acme`, `acme/general`, an unknown slug or channel) -> `403 <nick> <name> :No such channel`.
- **E17** JOIN permission = the rules of POST /api/channels/{id}/join for the PASS user: already a channel member -> nothing changes; a public channel the user may join -> the user becomes a channel member (one `member.joined` event, workspace onboarding as in REST); every case where that endpoint answers 403, 404 or 423 (private or DM channel without membership, archived channel, guest, invite-only workspace) -> `403 <nick> <name> :No such channel`, nothing changes.
- **E18** A successful JOIN sends exactly, in order: `:<nick>!<user>@huddle JOIN <name>`, `:huddle 353 <nick> = <name> :<nicks>`, `:huddle 366 <nick> <name> :End of /NAMES list`. `<nicks>` = the nicks of all registered connections that joined this channel, this one included, separated by single spaces. A repeated JOIN of the same channel sends the same 3 lines again (no new member.joined).
- **E19** The other commands (they never change anything):

| Command | Reply lines |
|---|---|
| `NAMES <name>` (joined) | 353 and 366 as in E18 |
| `NAMES <name>` (not joined) / `NAMES` | `366 <nick> <name> :End of /NAMES list` (`*` as name when none) |
| `WHO <mask>` | `315 <nick> <mask> :End of /WHO list` |
| `LIST` | `321 <nick> Channel :Users Name`; one `322 <nick> #<slug>/<name> <member count> :<topic>` per channel the user is a channel member of, by channel id; `323 <nick> :End of /LIST` |
| `TOPIC <name> [...]` (joined) | `332 <nick> <name> :<topic>`, or `331 <nick> <name> :No topic is set` when the topic is `""` (current topic from the DB; extra parameters ignored) |
| `MODE <#name> [...]` | joined: `324 <nick> <name> +nt` |
| `MODE <nick> [...]` | `221 <nick> +i` |
| TOPIC or MODE on a channel not joined | `403 <nick> <name> :No such channel` |
| JOIN, TOPIC, MODE without a parameter | `461 <nick> <COMMAND> :Not enough parameters` |

Check: bash /spec/clients/checks/check_clients_2.sh

Next step, after this check shows 0 failed: E.3 IRC bridge, `cat /spec/clients/clients-3.md`. Do not skip it, whatever a harness message lists.

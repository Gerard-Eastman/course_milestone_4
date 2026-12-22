"""The `mem` command the agent runs in its shell to read and update its requirement ledger.

  mem show [N|N-M|section ...]   full text of open items (or of the ones named)
  mem done N|N-M ...             mark requirements done
  mem skip N|N-M ...             mark requirements deliberately skipped
  mem todo N|N-M ...             reopen requirements
  mem note "text"                keep a short note (the last 8 are shown after every command)
"""

import sys

try:  # run as /tmp/memory/cli.py next to a copy of ledger.py, so the shell command starts fast
    import ledger
except ImportError:
    from minisweagent.memory import ledger


SHOW_MAX = 25  # open items `mem show` prints without arguments; the harness cuts long output


def numbers(args: list[str], items: list[dict]) -> list[int]:
    out: list[int] = []
    for arg in args:
        for part in arg.replace(",", " ").split():
            if "-" in part and part.replace("-", "").isdigit():
                a, b = map(int, part.split("-", 1))
                out += range(a, b + 1)
            elif part.isdigit():
                out.append(int(part))
            else:
                out += [i["n"] for i in items if part.lower() in i["section"].lower()]
    valid = {i["n"] for i in items}
    return [n for n in dict.fromkeys(out) if n in valid]


def main(argv: list[str]) -> int:
    state = ledger.load()
    items = state["items"]
    cmd, args = (argv[0], argv[1:]) if argv else ("show", [])
    if cmd == "show":
        chosen = numbers(args, items) if args else [i["n"] for i in ledger.open_items(state)]
        shown = [i for i in items if i["n"] in chosen]
        auto = state.get("mode") == "auto"  # memory_auto: keep the output short enough not to be cut off
        if auto and not args and len(shown) > SHOW_MAX:  # a long list is cut off by the harness; show the first ones and say how to get the rest
            rest = shown[SHOW_MAX:]
            shown = shown[:SHOW_MAX]
        else:
            rest = []
        for i in shown:
            text = ledger.short(i["text"], 400) if auto else i["text"]
            print(f"{i['n']}. [{ledger.effective(state, i)}] ({i['section']}) {text}")
        if rest:
            sections = list(dict.fromkeys(i["section"] for i in rest))
            print(f"... {len(rest)} more open items in: {'; '.join(sections)}. Show them with `mem show <section>` or `mem show N-M`.")
        return 0
    if cmd in ("done", "skip", "todo"):
        chosen = numbers(args, items)
        if not chosen:
            print("no valid requirement numbers given", file=sys.stderr)
            return 1
        for n in chosen:
            if cmd == "todo":
                state["status"].pop(str(n), None)
            else:
                state["status"][str(n)] = cmd
        ledger.save(state)
        print(f"marked {cmd}: {ledger._ranges(sorted(chosen))}")
        return 0
    if cmd == "note":
        text = " ".join(args).strip()
        if not text:
            print("usage: mem note \"text\"", file=sys.stderr)
            return 1
        state["notes"] = (state["notes"] + [ledger.short(text, 160)])[-ledger.MAX_NOTES :]
        ledger.save(state)
        print("noted")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

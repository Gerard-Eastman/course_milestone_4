"""The `ckpt` command the agent runs in its shell.

  ckpt list                      every checkpoint of /app's source files
  ckpt diff N [--stat] [FILE..]  what changed in /app since checkpoint N
  ckpt diff N M [--stat] [FILE..] what changed from checkpoint N to checkpoint M
  ckpt restore N                 put /app's source files back to checkpoint N (current code is saved first)
  ckpt save [label]              save a checkpoint now
"""

import sys

if __package__:
    from minisweagent.checkpoint import store
else:  # run from the copy in /tmp/checkpoints/bin, so the command starts fast
    import store


def main(argv: list[str]) -> int:
    cmd, args = (argv[0], argv[1:]) if argv else ("list", [])
    index = store.load()
    if cmd == "list":
        if not index["checkpoints"]:
            print("no checkpoints yet")
        for c in index["checkpoints"]:
            print(store.describe(c))
        current = store.by_fingerprint(index, store.fingerprint())
        print(f"/app now matches checkpoint {current['n']}." if current else "/app has changes after the last checkpoint.")
        return 0
    if cmd in ("diff", "restore") and (not args or not args[0].isdigit() or store.find(index, int(args[0])) is None):
        print(f"usage: ckpt {cmd} N, where N is a checkpoint number from `ckpt list`", file=sys.stderr)
        return 1
    if cmd == "diff":
        rest = [a for a in args[1:] if a != "--stat"]
        to = int(rest.pop(0)) if rest and rest[0].isdigit() and store.find(index, int(rest[0])) is not None else None
        print(store.diff(int(args[0]), stat="--stat" in args, only=rest, to=to))
        return 0
    if cmd == "restore":
        backup, removed, written = store.restore(int(args[0]), None)
        print(f"/app's source files are back to checkpoint {args[0]} (your previous code is checkpoint {backup['n']}).")
        print("rewritten: " + (", ".join(written) or "none") + "; removed: " + (", ".join(removed) or "none"))
        print("Restart your cluster so the running processes use this code.")
        return 0
    if cmd == "save":
        c = store.snapshot(None, "manual", " ".join(args)[:80])
        print(f"saved checkpoint {c['n']} ({len(c['files'])} files)")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

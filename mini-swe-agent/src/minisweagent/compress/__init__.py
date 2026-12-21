"""Context compaction for mini-swe-agent (milestone 4, improvement 4).

mini-swe-agent sends the whole conversation to the model at every step, so a command's output is paid
for again at every later step. In our milestone 3 runs over 95% of the cost was input tokens, and about one
fifth of those were old copies of the harness's own <memory> block. This module builds the message list that
is sent to the model; the saved trajectory keeps every message in full.

Three rules, none of which calls a model:

1. State blocks are sticky notes. <memory>, <checkpoint> and the harness status line describe the
   state at one moment, so only the newest copy is sent.
2. Old command output is masked. Outputs older than the last KEEP observations keep their first and
   last lines and a note saying how much was removed. The agent's own messages (its reasoning and its
   commands) are never changed.
   How much of an old output is kept depends on its relevance to what the agent has to do next (the
   idea of PACE, Wei et al., ACL 2026, without a model): lines that report an error, or that mention
   what the newest harness report says is failing or a file the agent just touched, are kept as well.
   The short form is fixed when an output is first masked, so the prefix stays stable afterwards.
3. The last word of the harness is pinned. The newest refused submit (the list of failing probes) and
   the newest harness check report are sent in full however old they are.

4. The spec is reference material. The output of a command that reads files under /spec (the spec's
   text or the source of its checks; not the output of running a check) is never masked. Our first
   milestone 4 runs masked it like any other output, and the agent then built from the 450 characters
   that were left: with Genrui's spec those runs passed 102 to 179 of its 218 rules, and the same
   setup without compaction 206 to 216. Reading the spec was over half of all command output.

Masking moves forward in batches of BATCH observations, not at every step, so the conversation's
prefix stays the same between two batches and the provider's prompt cache keeps working.

Switched by `agent.compress_context` in the prompts yaml. Fails open: on any error the full
conversation is sent.
"""

import json
import re
from pathlib import Path

KEEP = 10  # the newest observations that are always sent in full
BATCH = 8  # masking advances when KEEP + BATCH full observations have piled up
HEAD, TAIL = 300, 150  # characters kept from the start and the end of a masked output
MIN_SAVING = 300  # outputs that would shrink by less than this are sent as they are
SALIENT_LINES, SALIENT_WIDTH = 4, 160  # relevant lines kept from the removed middle of an old output
ERRORISH = re.compile(r"Traceback|Error|Exception|FAIL|expected|refused|denied|not found|\b(?:401|403|404|409|500)\b")
ROUTE_PART = re.compile(r"/api/[\w/{}.\- ]*")
FILE_NAME = re.compile(r"\b[\w\-]+\.(?:py|js|ts|html|css|sh|json|go|rs)\b")
STOP_PARTS = {"api", "id", "slug", "the", "own"}
PINNED_EVENTS = ("submit_refused", "rolled_back", "harness_check")
REFERENCE_DIR = "/spec/"
CHECK_RUN = re.compile(r"(?:^|[;&|]\s*|\b(?:bash|sh|timeout \d+)\s+)(?:\w+=\S+\s+)*(?:bash\s+|sh\s+)?/spec/\S*check\S*\.sh")

STATE_BLOCKS = re.compile(r"\n?<(memory|checkpoint)>\n.*?\n</\1>", re.S)
STATUS_LINE = re.compile(r"\n?\[harness\] time [^\n]*")
EMPTY_HARNESS = re.compile(r"\n?<harness>\s*</harness>")
NOTE = "[harness: {n} characters of this old output were removed to save budget. The files in /app and the memory block are current; run the command again if you need this output.]"


def strip_state(content: str) -> str:
    """Remove the state blocks (they are repeated, newer, in the last observation)."""
    content = STATUS_LINE.sub("", STATE_BLOCKS.sub("", content))
    return EMPTY_HARNESS.sub("", content)


def focus_terms(messages: list[dict]) -> set[str]:
    """What the agent is working on: the route parts named by the newest harness report and the files its
    last three commands touched. Used only to choose which lines of an old output are worth keeping."""
    terms: set[str] = set()
    report = next((m for m in reversed(messages) if m.get("extra", {}).get("harness_event") in PINNED_EVENTS), None)
    if report is not None:
        for route in ROUTE_PART.findall(report.get("content", ""))[:60]:
            terms |= {part for part in re.split(r"[/{} ]+", route) if len(part) >= 4 and part not in STOP_PARTS}
    commands = [m.get("content", "") for m in messages if m.get("role") == "assistant"][-3:]
    for command in commands:
        terms |= set(FILE_NAME.findall(command)[:20])
    return terms


def salient(middle: str, terms: set[str]) -> list[str]:
    """The lines of a removed middle part worth keeping: errors, and lines that mention two focus terms."""
    scored = []
    for n, line in enumerate(middle.splitlines()):
        if not line.strip():
            continue
        score = (2 if ERRORISH.search(line) else 0) + sum(t in line for t in terms)
        if score >= 2:
            scored.append((score, n, line.strip()[:SALIENT_WIDTH]))
    best = sorted(sorted(scored, reverse=True)[:SALIENT_LINES], key=lambda t: t[1])  # the best ones, in their order
    return [line for _, _, line in best]


def command_of(messages: list[dict], i: int) -> str:
    """The command whose output is observation i (the assistant message before it)."""
    before = messages[i - 1] if i > 0 else {}
    if before.get("role") != "assistant":
        return ""
    actions = before.get("extra", {}).get("actions") or []
    if actions and isinstance(actions[0], dict):
        return actions[0].get("command", "") or ""
    return before.get("content", "") if isinstance(before.get("content"), str) else ""


def reads_reference(command: str) -> bool:
    """Does the command read the spec (rule 4)? Running one of the spec's checks does not count."""
    return REFERENCE_DIR in command and not CHECK_RUN.search(command)


def mask_output(text: str, terms: set[str] | None = None) -> str:
    if len(text) - HEAD - TAIL < MIN_SAVING:
        return text
    head, tail = text[:HEAD], text[-TAIL:] if TAIL else ""
    head = head[: head.rfind("\n") + 1] or head  # cut at line ends where there is one
    tail = tail[tail.find("\n") + 1 :] or tail
    kept = salient(text[len(head) : len(text) - len(tail)], terms) if terms is not None else []
    removed = len(text) - len(head) - len(tail) - sum(len(line) for line in kept)
    note = NOTE.format(n=removed) + (" Lines kept from it:" if kept else "")
    return "\n".join(part for part in (head.rstrip(), note, *kept, "[...]" if kept else "", tail.lstrip()) if part)


def masked(message: dict, terms: set[str] | None = None) -> str:
    """The short form of an old observation."""
    extra = message.get("extra", {})
    if "raw_output" not in extra:  # a rejected reply (format error) or another harness message
        first = message["content"].strip().split("\n", 1)[0]
        return first if len(message["content"]) < 400 else f"{first[:200]}\n[harness: the rest of this old message was removed to save budget.]"
    parts = []
    if extra.get("exception_info"):
        parts.append(f"<exception>{extra['exception_info']}</exception>")
    parts.append(f"<returncode>{extra.get('returncode')}</returncode>")
    parts.append(f"<output>\n{mask_output(extra['raw_output'] or '', terms)}\n</output>")
    return "\n".join(parts)


class Compactor:
    def __init__(self, keep: int = KEEP, batch: int = BATCH, log_dir: Path | None = None):
        self.keep, self.batch, self.log_dir = keep, batch, log_dir
        self.masked_upto = 0  # this many of the oldest observations are sent in their short form
        self.short: dict[int, str] = {}  # message index -> its short form, fixed when it is first masked
        self.reference: dict[int, bool] = {}  # message index -> is it the output of reading the spec
        self.calls = 0
        self.sent_chars = self.full_chars = 0

    def view(self, messages: list[dict]) -> list[dict]:
        """The messages to send: same roles and order, shorter content for old observations."""
        obs = [i for i, m in enumerate(messages) if i >= 2 and m.get("role") == "user" and isinstance(m.get("content"), str)]
        if len(obs) - self.masked_upto > self.keep + self.batch:
            self.masked_upto = len(obs) - self.keep
        pinned = set()
        for event in PINNED_EVENTS:
            last = next((i for i in reversed(obs) if messages[i].get("extra", {}).get("harness_event") == event), None)
            if last is not None:
                pinned.add(last)
        out = list(messages)
        terms = None  # worked out only when something is masked for the first time
        for rank, i in enumerate(obs[:-1]):  # the newest observation is always sent as it is
            m = messages[i]
            if i not in self.reference:
                self.reference[i] = reads_reference(command_of(messages, i))
            if rank < self.masked_upto and i not in pinned and not self.reference[i]:
                if i not in self.short:
                    terms = terms if terms is not None else focus_terms(messages)
                    self.short[i] = masked(m, terms)
                out[i] = {**m, "content": self.short[i]}
            else:
                out[i] = {**m, "content": strip_state(m["content"])}
        self._log(messages, out, len(obs))
        return out

    def _log(self, full: list[dict], sent: list[dict], n_obs: int) -> None:
        self.calls += 1
        size = lambda ms: sum(len(m["content"]) for m in ms if isinstance(m.get("content"), str))  # noqa: E731
        a, b = size(full), size(sent)
        self.full_chars += a
        self.sent_chars += b
        if self.log_dir is None:
            return
        try:
            with (self.log_dir / "compress_events.jsonl").open("a") as f:
                f.write(json.dumps({"call": self.calls, "observations": n_obs, "masked": min(self.masked_upto, n_obs), "full_chars": a, "sent_chars": b}) + "\n")
        except OSError:
            pass

    def stats(self) -> dict:
        saved = 1 - self.sent_chars / self.full_chars if self.full_chars else 0.0
        return {"calls": self.calls, "masked_observations": self.masked_upto, "reference_observations": sum(self.reference.values()), "full_chars": self.full_chars, "sent_chars": self.sent_chars, "saved_fraction": round(saved, 3)}

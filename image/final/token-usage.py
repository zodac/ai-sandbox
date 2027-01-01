#!/usr/bin/env python3
"""Report where Claude Code's tokens went in this project, from the session transcripts it keeps.

Run by the /token-usage skill (skills/token-usage/SKILL.md), or by hand. It reads every transcript under
~/.claude/projects and prints a short summary, so that hundreds of MB of transcripts never have to enter
Claude's context. Read-only, stdlib only.

What a quick count of the transcripts gets wrong, and this handles:
  - One response is written as several lines (one per content block), each repeating the same usage: adding
    the lines up counts the output 2-3 times. Requests are counted once per message id, across files too,
    because a forked or resumed session can copy earlier lines into a new transcript.
  - projects/<host path> is a symlink to projects/-work (launch.sh), so following it counts it all twice.
  - Token kinds differ up to 200-fold in price, and models more, so raw totals say little: nearly all of
    them are cheap cache reads. So everything is ranked by cost at the API's list prices (see price()): a
    yardstick, not a bill - a subscription isn't charged by the token.
"""

# ruff: file-ignore[print] the report is what this prints

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

# $ per million input tokens, and what a cache read costs relative to that, from
# https://platform.claude.com/docs/en/about-claude/pricing (December 2026). First match wins; a model that is
# not here is priced as the default, and the report says so. Output and cache writes are the same multiple of
# the input price for every model.
PRICES = (
    (re.compile(r"(fable|mythos)-5-2"), 8, 0.025),
    (re.compile(r"(fable|mythos)-5-1"), 10, 0.025),
    (re.compile(r"(fable|mythos)-5(?!-\d(?!\d))"), 10, 0.1),
    (re.compile(r"opus-5-[56]"), 4, 0.05),
    (re.compile(r"opus-(5(?!-\d(?!\d))|4-[5-8])"), 5, 0.1),
    (re.compile(r"sonnet-5-[56]"), 2, 0.05),
    (re.compile(r"sonnet-5(?!-\d(?!\d))"), 2, 0.1),
    (re.compile(r"sonnet-4"), 3, 0.1),
    (re.compile(r"haiku-5-5"), 0.1, 0.1),
    (re.compile(r"haiku-4-5"), 1, 0.1),
)
DEFAULT_PRICE = (4, 0.05)
WRITE_5M, WRITE_1H, OUTPUT = 1.25, 2.0, 5.0
# Haiku 5.5 costs five times as much for a prompt over 100,000 tokens; fast mode doubles any price.
LONG_PROMPT, LONG_PROMPT_FACTOR, FAST_FACTOR = 100_000, 5, 2

# Rough: text runs at about 3 characters a token on recent models. Only for sizing tool output and
# instruction files, which the transcripts give no token count for.
CHARS_PER_TOKEN = 3
# A request that reads at least this much less from the cache than the one before it had in its context, and
# less than half of it: the conversation's cache was lost and had to be written again.
REWRITE_MIN = 20_000
# How long the cache lasts at most.
CACHE_HOURS = 1
# How many files deep Claude follows the imports of an instruction file.
MAX_IMPORT_DEPTH = 5
# A file read less often than this isn't worth a row.
MIN_READS = 3
# Commands whose first argument says what was run (`git log`, `docker build`).
SUBCOMMANDS = {"git", "docker", "gh", "npm", "npx", "mvn", "./mvnw", "gradle", "./gradlew", "adb"}


def price(usage: dict[str, Any], model: str) -> tuple[float, ...]:
    """Return what one response cost in $, by kind: (input, cache write, cache read, output)."""
    base, read_rate = next(((base, rate) for pattern, base, rate in PRICES if pattern.search(model)), DEFAULT_PRICE)
    fresh = usage.get("input_tokens") or 0
    written = usage.get("cache_creation_input_tokens") or 0
    read = usage.get("cache_read_input_tokens") or 0
    if "haiku-5-5" in model and fresh + written + read > LONG_PROMPT:
        base *= LONG_PROMPT_FACTOR
    if usage.get("speed") == "fast":
        base *= FAST_FACTOR
    five_minute = (usage.get("cache_creation") or {}).get("ephemeral_5m_input_tokens") or 0
    tokens = (
        fresh,
        five_minute * WRITE_5M + max(written - five_minute, 0) * WRITE_1H,
        read * read_rate,
        (usage.get("output_tokens") or 0) * OUTPUT,
    )
    return tuple(count * base / 1e6 for count in tokens)


def when(record: dict[str, Any]) -> datetime | None:
    """Return the time of a transcript's line, if it has one."""
    try:
        return datetime.fromisoformat(record["timestamp"])
    except (KeyError, AttributeError, ValueError):
        return None


def command_name(command: str) -> str:
    """Return what a Bash call ran: its first command that is not a `cd`, a comment or an assignment."""
    for part in re.split(r"&&|\|\||[;\n|]", command):
        words = part.split()
        while words and re.match(r"\w+=", words[0]):
            words.pop(0)
        if not words or words[0].startswith("#") or words[0] in {"cd", "set", "export", "echo", "sleep"}:
            continue
        if words[0] in SUBCOMMANDS:
            argument = next((word for word in words[1:] if re.fullmatch(r"[\w:-]+", word) and word[0] != "-"), "")
            return f"{words[0]} {argument}".strip()
        return words[0].rpartition("/")[2][:40]
    return "(other)"


def result_size(content: str | list | None) -> tuple[int, int]:
    """Return (characters of text, images) in a tool result."""
    if isinstance(content, str):
        return len(content), 0
    blocks = [block for block in content or [] if isinstance(block, dict)]
    return (sum(len(block.get("text") or "") for block in blocks),
            sum(block.get("type") == "image" for block in blocks))


def prompt_text(record: dict[str, Any]) -> str | None:
    """Return the text the user typed, or None for a tool result, a system note or a command's output."""
    if record.get("type") != "user" or record.get("isMeta"):
        return None
    content = (record.get("message") or {}).get("content")
    if isinstance(content, list):
        content = next((block.get("text") for block in content
                        if isinstance(block, dict) and block.get("type") == "text"), None)
    if not isinstance(content, str) or content.lstrip().startswith("<"):
        return None
    return " ".join(content.split())


class Request:
    """One response of the model, and what it cost."""

    def __init__(self, record: dict[str, Any], message: dict[str, Any], session: str, *, sidechain: bool) -> None:
        """Take the response's first line in the transcript."""
        self.time = when(record)
        self.model = message.get("model") or "?"
        self.session = session
        self.sidechain = sidechain
        self.update(message["usage"])

    def update(self, usage: dict[str, Any]) -> None:
        """Take the usage of a later line, which repeats it: an early one can hold an unfinished output count."""
        if (usage.get("output_tokens") or 0) < getattr(self, "output", 0):
            return
        self.fresh = usage.get("input_tokens") or 0
        self.written = usage.get("cache_creation_input_tokens") or 0
        self.read = usage.get("cache_read_input_tokens") or 0
        self.output = usage.get("output_tokens") or 0
        self.context = self.fresh + self.written + self.read
        self.costs = price(usage, self.model)
        self.cost = sum(self.costs)


class Report:
    """Everything counted in the transcripts."""

    def __init__(self, since: datetime | None) -> None:
        """Count from a time on, or all there is."""
        self.since = since
        self.requests = {}
        self.results_seen = set()
        self.titles = {}
        self.starts = []
        self.rewrites = []
        self.compactions = 0
        self.tools = defaultdict(lambda: [0, 0, 0, 0])  # name → calls, est. tokens, re-sent tokens, images
        self.commands = defaultdict(lambda: [0, 0, 0, 0])
        self.largest = []
        self.reads = Counter()
        self.bad_lines = 0

    def included(self, time: datetime | None) -> bool:
        """Return whether the report covers that time."""
        return self.since is None or (time is not None and time >= self.since)

    def add_file(self, path: Path, session: str, *, sidechain: bool) -> None:
        """Count one transcript: a session's own, or that of one of its subagents (sidechain)."""
        calls = {}      # tool_use id → (tool, label)
        pending = []    # results still in the context: [tool, label, est. tokens, images, requests since]
        count = 0
        previous = None
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                try:
                    record = json.loads(line)
                except ValueError:
                    self.bad_lines += 1  # the last line of a session still being written
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("subtype") == "compact_boundary":
                    if self.included(when(record)):
                        self.compactions += 1
                    self.settle(pending)
                    # The summary that replaces the conversation is always written anew: not a lost cache.
                    previous = None
                    continue
                message = record.get("message")
                if not isinstance(message, dict):
                    continue
                if not sidechain:
                    self.note_title(record, session)
                if record.get("type") == "assistant" and message.get("usage") and message.get("id") \
                        and message.get("model") != "<synthetic>":
                    known = self.requests.get(message["id"])
                    if known:
                        known.update(message["usage"])
                        count += 1 if known.session != session else 0
                    else:
                        request = Request(record, message, session, sidechain=sidechain)
                        self.requests[message["id"]] = request
                        self.note_request(request, previous, first=count == 0 and not sidechain)
                        previous = request
                        count += 1
                        for result in pending:
                            result[4] += 1
                if isinstance(message.get("content"), list):
                    self.add_blocks(message["content"], when(record), calls, pending)
        self.settle(pending)

    def note_title(self, record: dict[str, Any], session: str) -> None:
        """Keep the session's first prompt, which tells it from the others."""
        if session not in self.titles and (text := prompt_text(record)):
            self.titles[session] = text

    def note_request(self, request: Request, previous: Request | None, *, first: bool) -> None:
        """Count the context a session started with, or a cache lost since the previous request."""
        if not self.included(request.time):
            return
        if first:
            self.starts.append(request.context)
        elif previous and previous.context - request.read >= max(REWRITE_MIN, previous.context / 2):
            idle = request.time - previous.time if request.time and previous.time else timedelta(0)
            lost = request.costs[1] * min((previous.context - request.read) / max(request.written, 1), 1)
            self.rewrites.append((lost, previous.model != request.model, idle > timedelta(hours=CACHE_HOURS)))

    def add_blocks(self, blocks: list, time: datetime | None, calls: dict[str | None, tuple[str, str]], pending: list[list]) -> None:
        """Note the tool calls in a message, and the size of the results."""
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name = block.get("name") or "?"
                arguments = block.get("input") if isinstance(block.get("input"), dict) else {}
                label = str(arguments.get("command") or arguments.get("file_path") or arguments.get("url") or "")
                calls[block.get("id")] = (name, label)
            elif block.get("type") == "tool_result":
                identifier = block.get("tool_use_id")
                if identifier in self.results_seen or not self.included(time):
                    continue
                self.results_seen.add(identifier)
                name, label = calls.get(identifier, ("?", ""))
                characters, images = result_size(block.get("content"))
                pending.append([name, label, characters // CHARS_PER_TOKEN, images, 0])
                if name == "Read":
                    self.reads[label] += 1

    def settle(self, pending: list[list]) -> None:
        """Book each tool result, with the tokens re-sent for it.

        That is its size times the requests that came after the one that first read it, until the conversation was
        compacted or ended.
        """
        for name, label, tokens, images, requests in pending:
            resent = tokens * max(requests - 1, 0)
            rows = [self.tools[name]]
            if name == "Bash":
                rows.append(self.commands[command_name(label)])
            for row in rows:
                for index, value in enumerate((1, tokens, resent, images)):
                    row[index] += value
            self.largest.append((tokens, name, label))
        pending.clear()


def short(number: float) -> str:
    """Return a count in thousands or millions."""
    for limit, suffix in ((1e6, "M"), (1e3, "k")):
        if number >= limit:
            return f"{number / limit:.1f}{suffix}"
    return str(round(number))


def dollars(amount: float) -> str:
    """Return an amount of money."""
    return f"${amount:,.2f}"


def percent(part: float, whole: float) -> str:
    """Return the share that part is of the whole."""
    return f"{100 * part / whole:.0f}%" if whole else "-"


def table(title: str, header: Sequence[str], rows: Sequence[Sequence]) -> None:
    """Print a Markdown table under a heading, or nothing if it would be empty."""
    if not rows:
        return
    print(f"\n## {title}\n")
    print("| " + " | ".join(header) + " |")
    print("|" + " --- |" * len(header))
    for row in rows:
        print("| " + " | ".join(str(cell).replace("|", "\\|") for cell in row) + " |")


def clip(text: str, length: int = 70) -> str:
    """Return the text on one line, cut to the length."""
    text = " ".join(text.split())
    return text if len(text) <= length else text[: length - 1] + "…"


def instruction_files(root: Path) -> dict[Path, int]:
    """Return the estimated tokens of the instruction files loaded into every session, with what they import (`@path`, up to 5 deep)."""
    found = {}

    def add(path: Path, depth: int) -> None:
        try:
            path = path.resolve()
            if path in found or not path.is_file():
                return
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        found[path] = len(text) // CHARS_PER_TOKEN
        if depth < MAX_IMPORT_DEPTH:
            prose = re.sub(r"```.*?```|`[^`\n]*`", "", text, flags=re.DOTALL)
            for target in re.findall(r"(?:^|\s)@([\w~./-]+)", prose):
                add(path.parent / Path(target).expanduser(), depth + 1)

    for name in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"):
        add(root / name, 0)
    add(Path("/etc/claude-code/CLAUDE.md"), 0)
    return found


def display(path: str | Path, root: Path) -> str:
    """Return a path relative to the project, which older sessions saw at /work (see mirrored_path in sandbox.sh)."""
    for base in (root, Path("/work")):
        try:
            return str(Path(path).relative_to(base))
        except ValueError:
            continue
    return str(path)


def print_kinds(requests: list[Request], total: float) -> None:
    """Print the tokens and cost of each kind, and of each model."""
    kinds = ("input, uncached", "cache writes", "cache reads", "output")
    raw = [sum(getattr(request, field) for request in requests) for field in ("fresh", "written", "read", "output")]
    costs = [sum(request.costs[index] for request in requests) for index in range(4)]
    table("By kind", ("kind", "tokens", "cost", "share"),
          [(kind, short(tokens), dollars(cost), percent(cost, total))
           for kind, tokens, cost in zip(kinds, raw, costs, strict=True)])

    models = defaultdict(lambda: [0, 0])
    for request in requests:
        models[request.model][0] += 1
        models[request.model][1] += request.cost
    table("By model", ("model", "requests", "cost", "share"),
          [(model, count, dollars(cost), percent(cost, total))
           for model, (count, cost) in sorted(models.items(), key=lambda item: -item[1][1])])


def print_context(report: Report, sessions: dict[str, list[Request]], total: float) -> None:
    """Print how large the sessions' contexts got, and what the subagents and lost caches cost."""
    print("\n## Context\n")
    if report.starts:
        print(f"- At a session's first request: median {short(median(report.starts))}, "
              f"largest {short(max(report.starts))} tokens (system prompt, tools, skills, instruction files, "
              "first prompt).")
    peaks = [max(request.context for request in group) for group in sessions.values()]
    print(f"- At its largest: median {short(median(peaks))}, largest {short(max(peaks))} tokens. "
          f"Compactions: {report.compactions}.")
    side = sum(request.cost for group in sessions.values() for request in group if request.sidechain)
    print(f"- Subagents: {percent(side, total)} of cost.")
    lost = sum(cost for cost, _, _ in report.rewrites)
    print(f"- Cache lost and rewritten mid-session: {len(report.rewrites)} times, {percent(lost, total)} of "
          f"cost; {sum(idle for _, _, idle in report.rewrites)} after more than {CACHE_HOURS}h idle, "
          f"{sum(changed for _, changed, _ in report.rewrites)} on a change of model.")


def print_sessions(report: Report, sessions: dict[str, list[Request]], total: float, top: int) -> None:
    """Print the most expensive sessions."""
    ranked = sorted(sessions.items(), key=lambda item: -sum(request.cost for request in item[1]))
    rows = []
    for session, group in ranked[:top]:
        cost = sum(request.cost for request in group)
        started = min((request.time for request in group if request.time), default=None)
        rows.append((f"{started.astimezone():%Y-%m-%d}" if started else "?", session[:8], len(group),
                     short(max(request.context for request in group)), dollars(cost), percent(cost, total),
                     clip(report.titles.get(session, ""))))
    table("Most expensive sessions",
          ("started", "session", "requests", "largest context", "cost", "share", "first prompt"), rows)


def print_tools(report: Report, top: int, root: Path) -> None:
    """Print which tools, commands and files filled the context."""

    def tool_rows(source: dict[str, list[int]]) -> list[tuple]:
        ordered = sorted(source.items(), key=lambda item: -(item[1][1] + item[1][2]))
        return [(clip(name, 40), calls, short(tokens), short(resent), images)
                for name, (calls, tokens, resent, images) in ordered[:top]]

    header = ("calls", "est. tokens", "est. re-sent", "images")
    table("Tool output (re-sent = size x later requests that carried it)", ("tool", *header), tool_rows(report.tools))
    table("Bash output by command", ("first command", *header), tool_rows(report.commands))
    table("Largest single results", ("est. tokens", "tool", "call"),
          [(short(tokens), name, clip(label, 90))
           for tokens, name, label in sorted(report.largest, reverse=True)[:top] if tokens])
    table("Files read most often", ("reads", "file"),
          [(count, display(path, root)) for path, count in report.reads.most_common(top) if count >= MIN_READS])


def print_report(report: Report, top: int, root: Path) -> None:
    """Print the whole report, with at most top rows in a table."""
    requests = [request for request in report.requests.values() if report.included(request.time)]
    if not requests:
        print("No requests found in that period.")
        return
    total = sum(request.cost for request in requests)
    times = sorted(request.time for request in requests if request.time)
    sessions = defaultdict(list)
    for request in requests:
        sessions[request.session].append(request)

    print("# Token usage")
    if times:
        print(f"\n{times[0].astimezone():%Y-%m-%d} to {times[-1].astimezone():%Y-%m-%d}, "
              f"{len(sessions)} sessions, {len(requests)} requests. ", end="")
    print("Costs are at API list prices: a yardstick, not a bill, and up to a "
          "fifth low for a session, as Claude makes some requests it leaves out of the transcript.")
    unknown = sorted({request.model for request in requests
                      if not any(pattern.search(request.model) for pattern, _, _ in PRICES)})
    if unknown:
        print(f"\nNo price known for {', '.join(unknown)}: priced as Opus 5.6.")

    print_kinds(requests, total)
    print_context(report, sessions, total)
    print_sessions(report, sessions, total, top)
    print_tools(report, top, root)

    files = instruction_files(root)
    table("Instruction files loaded into every session", ("est. tokens", "file"),
          [(short(tokens), display(path, root)) for path, tokens in sorted(files.items(), key=lambda item: -item[1])])
    if report.bad_lines:
        print(f"\n{report.bad_lines} unreadable lines skipped.")


def main() -> None:
    """Read the transcripts, and print the report."""
    parser = argparse.ArgumentParser(description="Summarise Claude Code's token usage in this project.")
    parser.add_argument("--days", type=float, help="only the last DAYS days (default: all the history kept)")
    parser.add_argument("--session", help="only the session whose id starts with this")
    parser.add_argument("--top", type=int, default=8, help="rows per table (default: 8)")
    options = parser.parse_args()

    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    projects = config / "projects"
    since = datetime.now(UTC) - timedelta(days=options.days) if options.days else None
    files = []
    if projects.is_dir():
        for project in projects.iterdir():
            if project.is_symlink() or not project.is_dir():
                continue
            for path in project.rglob("*.jsonl"):
                parts = path.relative_to(project).parts
                # <session>.jsonl, or <session>/subagents/agent-<id>.jsonl (any depth)
                session = parts[0].removesuffix(".jsonl")
                if len(parts) > 1 and "subagents" not in parts:
                    continue
                if not options.session or session.startswith(options.session):
                    files.append((path.stat().st_mtime, path, session, len(parts) > 1))
    if not files:
        sys.exit(f"No transcripts found in {projects}" + (f" for session {options.session}" if options.session else ""))

    report = Report(since)
    # Oldest first, so that lines a forked session copied are booked to the original.
    for _, path, session, sidechain in sorted(files):
        report.add_file(path, session, sidechain=sidechain)
    print_report(report, options.top, Path.cwd())


if __name__ == "__main__":
    main()

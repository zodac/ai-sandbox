---
name: token-usage
description: Analyse Claude Code's own token usage in this project (cost, context size, token budget) and suggest what to change. Use only when the user asks about it.
argument-hint: "[days, or a session id]"
allowed-tools: Bash(sandbox-token-usage.py *)
---

# Token usage analysis

Work out where this project's Claude Code tokens go, and what would reduce them. What the user typed after the
command, if anything: "$ARGUMENTS" (a number means that many days; an id means one session; anything else is
what to focus on).

1. Run `sandbox-token-usage.py` from the project's root, with `--days N` or `--session ID` if asked for. **Never
   read the transcripts themselves** (`~/.claude/projects/`): they can be hundreds of MB. The script has already
   removed the duplicates in them, so don't recount.
2. Follow up on at most three of the largest costs, only as far as needed to name a fix: the script with
   `--session <id>` for an outlying session, or the instruction file, script or command behind a number.
3. Report.

## Reading the numbers

- Rank by cost, not by tokens: cache reads are nearly all of the tokens but a much smaller share of the cost. Costs
  are at API list prices, a yardstick for comparing. Don't call them what the user paid: a subscription isn't billed
  by the token.
- **Cache writes**: everything new in the context is written once. A cache lost mid-session writes the whole
  conversation again: after an hour idle, a fresh session is cheaper than continuing a long one.
- **Context at the first request** is paid for by every session and carried by each request. Instruction files are
  the part the project controls; the rest is the system prompt, tools, MCP servers and skills (`/context` shows it).
- **Re-sent** output is a result's size times the requests that carried it afterwards. A modest result early in a long
  session can cost more than a large one at the end. It is mostly cache reads, so weigh it as those.
- `est.` figures come from character counts, and images are only counted, not sized. Don't present them as exact.
- The history goes back `SANDBOX_HISTORY_DAYS` (default 14), and covers this project's sandbox only.

## The report

Keep it short:

- One or two sentences: the period, and the main driver.
- A table of the largest costs: what, its share, and the evidence.
- Up to five changes, largest saving first. Each names the exact thing to change (a file and section, a command and
  the flag that quietens it, a habit) and its likely effect: large, moderate or small. Leave out generic advice the
  numbers don't support. If usage already looks reasonable, say so.

Don't change any files. An instruction file is worth its tokens when it prevents mistakes, so propose moving rarely
needed detail to a file that is read on demand, rather than deleting it.

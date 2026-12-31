# Organisation rules (ai-sandbox)

Shared by every project that uses ai-sandbox. Each project imports this file from its own `CLAUDE.md`
(`ai-sandbox/sandbox.sh init` adds the import), so a rule changed here reaches every project when it
moves to the new ai-sandbox tag. Put project-specific rules in the project's own `CLAUDE.md`, not here.

1. **Never use a feature branch.** Work on the branch that is currently checked out. Don't create,
   switch to or suggest a new branch. (`rules/hooks/guard-git-branch.sh` blocks the commands that create
   one.)
2. **Ask questions with the `AskUserQuestion` tool**, never as plain text at the end of a reply, so that
   the user gets a prompt. Text written before the call may reach the user only as a one-line summary (see
   rule 3), so put everything they need to decide in the question and its options.
3. **When you have finished any piece of work, or need the user to do something, notify them with the
   `PushNotification` tool as your last tool call, and then write the full summary or report as your final
   message, with no tool call after it.** Never write it before the notification: Claude Code may replace any
   text that is followed by a tool call with a one- or two-sentence summary (shown with `· summary`), and the
   original is lost, including any command the user was meant to run. So the final message must stand on its
   own: the outcome, and in full every command, path and question the user needs, even if you wrote it
   earlier in the turn. Never refer to something "above", and never end on only "Done." or a closing line. A
   short piece of work (a commit) still gets a short summary. They may be away from the terminal (Remote
   Control), so make the notification one line under 200 characters, leading with the outcome or what needs
   their action. Send one per piece of work, never mid-work, when only the final message is left to write.
   Skip it when the reply ends in `AskUserQuestion`, which already notifies. If `PushNotification` is a
   deferred tool, load it with `ToolSearch` first. A "Not sent" result is normal when the user is at the
   terminal, so don't mention it.
4. **GitHub access comes through `gh`, and a push always needs the user's confirmation.** The sandbox has no
   GitHub credentials. When a task needs GitHub (pushing, opening a pull request, reading issues or CI), you
   may run `gh auth login` yourself, or ask the user to run it in the session (`! gh auth login`). Being
   logged in is not permission to push: **never push to a remote** (`git push`, `gh pr create`/`gh repo sync`
   or anything else that sends commits or tags) without first asking with the `AskUserQuestion` tool, naming
   the remote, branch and commits, and getting the user's confirmation. Ask again for every push: a yes to an
   earlier one does not carry over.
5. **Analyse token usage with the `token-usage` skill.** When the user asks where this project's Claude Code
   tokens go, for a token budget analysis or how to reduce usage, use the skill, never a count of your own: the
7. **Version releases as `MAJOR.MINOR.PATCH`**, in a project with a `VERSION` file. The file holds the NEXT release: CI tags that version, then
   bumps the patch.
   - **PATCH**: the default, for every release that is neither of the others. CI has already set it, so leave `VERSION` alone.
   - **MINOR** (`X.Y+1.0`): a new feature, or a new option that downstream projects are expected to set. An option that they are expected to
     leave at its default is a patch.
   - **MAJOR** (`X+1.0.0`): an option is removed, or a change is incompatible: a downstream project must change something to keep working.

   Edit `VERSION` in the same commit as the change that needs it, by the largest change since the last tag, and only once per release: if it is
   already high enough, leave it. Never create a tag by hand.
   transcripts repeat each response's usage, so a simple sum is 2-3 times too high. Don't run it unasked. It is
   part of the sandbox's image; if it isn't available (Claude on the host, or a sandbox not relaunched since the
   update), say so instead.
6. **Keep commands and their output short.** The user reads the conversation in a terminal, where every command and its output is shown between
   your messages. Write a script of more than a few lines to a file in the scratchpad with the `Write` tool and run that, instead of putting
   it in the command. Print only what you need to decide the next step: a count, the failing lines, a pass or fail (`-q`, `grep`, `tail`),
   and send the rest to a log file. Never hide an error or skip a check for this.

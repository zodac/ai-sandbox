# ai-sandbox

@../rules/CLAUDE.md

A reusable, disposable Docker sandbox for running AI agents (mostly Claude Code with
`--dangerously-skip-permissions`) against a project, isolated from the host. A project consumes this
repo as a **git submodule** and launches the sandbox from IntelliJ (no extra plugins) with a Shell
Script run configuration pointing at `$PROJECT_DIR$/ai-sandbox/sandbox.sh`.

## Status

Released as `1.0.0` (2026-10-29). **DiceFive is migrated** (its commit `3ac5e510`), and so are **Diurnal**
(2026-11-06) and **Homelab** (2026-11-19, its commit `bfac6c1`; named `home_theatre` until 2026-12-31); Spring Boot is
not yet - the user will ask to continue later (see `.claude/reference/migrating.md`).
Origin: <https://github.com/zodac/ai-sandbox>. Repo map:

- `sandbox.sh` - the host launcher (all commands). `init` sets a project up, ONCE. `update` is the only
  way to a new release: it moves the submodule to the newest tag and exec's that version's
  `init --update` (`add_release_content`), which adds the release's new settings and never overwrites the
  project's files - except the run configs, which it syncs to the release (adds, overwrites, removes any
  `.run/Claude Sandbox*.run.xml` the release no longer has; from 1.3.0) and removes every other
  `Claude Sandbox` config IntelliJ could load instead of them (see `.claude/reference/gotchas.md`).
  So a release's migrations belong in `add_release_content`, idempotent; one that must change
  an existing file is a step of its own there. `init` on a set-up project (`sandbox.conf` exists) fails
  and suggests `update`; the `update` of 1.2.2 and older exec's the new release's plain `init`, so that
  upgrade ends in the error, with the submodule moved, and a second `update` adds the content.
- `host/` - what runs on the host besides the launcher (`ide-relay.py`, see *IDE context*; `login-relay.py`, see
  *Browser sign-in*).
- `image/base/` - the shared base image; `image/layers/` - the optional ones; `image/final/` - Claude Code + entrypoint/launch/setup.
- `templates/` - what `init` copies (`configuration/`, once) and `update` adds when new (the IntelliJ `run/` configs).
- `rules/CLAUDE.md` - the organisation rules every consuming project shares. `init` adds an import of it
  to the project's `CLAUDE.md` (`@../ai-sandbox/...` from `.claude/CLAUDE.md`, because an import path is
  relative to the file holding it, and an unresolved one is dropped silently). `init` also sets
  `"attribution": false` in the project's `.claude/settings.json` and registers the guards in
  `rules/hooks/` (today `guard-git-branch.sh`, rule 1) as `"$CLAUDE_PROJECT_DIR"/<submodule>/rules/hooks/...`
  PreToolUse hooks; `setup.sh` runs `rules/hooks/tests/` on every open and warns about an unregistered
  one. Those in `rules/hooks/optional/` are for the projects that register them themselves. This repo imports its working-tree copy (above) and has
  the same settings.
- `ai-sandbox-configuration/`, `.idea/runConfigurations/` - this repo is **its own sandbox**, running its
  working tree (`self_hosted` in `sandbox.sh`: a config dir of its own and no superproject → `PROJECT_DIR`
  is the repo). Not a self-submodule: every tag would gitlink the previous one, nesting a copy per release
  under any consumer that clones `--recursive`. `init` refuses here; its outputs are committed by hand (the
  run configurations are the templates with `@SANDBOX_DIR@/` removed, in `.idea/runConfigurations/` -
  never `.run/`, see *Run configs* below). A broken edit to `image/` or `sandbox.sh` breaks this sandbox
  too - fix it from the host.
- `examples/android-gradle` (from DiceFive) and `examples/java-maven` (from Diurnal) - complete
  project configurations, both built and verified.
- `code-quality-config/` - a submodule (pinned to a tag, like in every project) holding the shared gate, updater, linters and rules;
  `.github/scripts/lint_and_tests.sh` and `update_dependency_versions.sh` only call it. What is particular to this repo is in
  `code-quality-config-overrides/`. Publish's `lint` job runs the gate before it tags (so a docs-only push is never linted in CI). Run it
  before handing work back.
- `VERSION` + `RELEASE_NOTES.md` + `.github/workflows/publish.yml` - every push to `master` is built, tagged X.Y.Z and released,
  then VERSION is bumped and the notes are emptied, by code-quality-config's `scripts/release/`. Write in RELEASE_NOTES.md what a project
  must know or change; the commits are listed by themselves. Consuming projects pin a tag, never a
  branch. `.github/scripts/update_dependency_versions.sh` bumps every pin here (the Dockerfiles, the GitHub Actions and
  code-quality-config). The images are the
  shared step's; the Debian packages are `update_dockerfiles.sh`'s, which `sandbox.sh update-versions` runs for a project: it must
  stay self-contained, as the nested code-quality-config isn't checked out there;
  `.github/workflows/monthly_version_update.yml` runs it
  monthly, through code-quality-config's shared `monthly_update.yml` (its push can touch workflows and triggers Publish): a dead Debian
  pin breaks a clean build.

## Layout in a consuming project

```text
<project>/
├── ai-sandbox/                    ← this repo (submodule; never edited per project)
└── ai-sandbox-configuration/      ← committed in the project (override with SANDBOX_CONFIG_DIR)
    ├── sandbox.conf               ← runtime settings (sourced bash variables; env vars override)
    ├── Dockerfile                 ← optional: `FROM ${BASE_IMAGE}`, adds the project's toolchains
    ├── setup.d/*.sh               ← optional: per-open setup hooks, run as `dev`
    ├── entrypoint.d/*.sh          ← optional: start-up hooks, run as root
    ├── bin/                       ← optional: helper scripts on PATH
    └── .claude-history/           ← ~/.claude bind mount (self-ignoring)
```

## Design decisions (agreed)

Only the rules are here. The mechanisms, the reasons, what was tested and what was rejected are in
`.claude/reference/design-decisions.md`: **read an entry there (grep its bold title) before changing, or
explaining, anything it covers**, and record new decisions there, with a line here.
(Not an `@` import, on purpose: that would load it into every session.)

- **Layered image**: shared base → optional layers (`SANDBOX_LAYERS`) → the project's Dockerfile → a thin final layer with Claude Code and
  the scripts. Downloads belong in their own build stages.
- **`sandbox.conf` has only what differs from the defaults**, in the template, the examples and every project.
- **Old images of the nested Docker go at each start** (`prune-images.sh`), by the date they arrived, never by the date they were made.
- **Base stays minimal**: what several projects need is an optional layer (`image/layers/`), the rest belongs in each project's Dockerfile.
- **A layer's versions are the project's** when they must match its code: `ARG`s in its Dockerfile, which `sandbox.sh` reads.
- **Version pins** keep the `# BEGIN DEBIAN PACKAGES` / `# END DEBIAN PACKAGES` shape the update scripts need.
- **No build-check suppressions**: fix a Docker build warning, never skip it.
- **A dead Debian pin is updated at launch**, and the session is told to review it. Never in `sandbox.sh build`.
- **Independence**: every docker name is the project's basename plus a hash of its path.
- **Parallel sessions share ONE container**: once-per-container work goes in `launch.sh`, per-session work in
  `session.sh`, which must be safe beside a live Claude. `supervisor.py` is PID 1.
- **Resume must keep working**: `run claude --dangerously-skip-permissions --continue|--resume`, verbatim.
- **IntelliJ run configs** contain only `$PROJECT_DIR$`-relative paths, no host paths or personal information.
- **Mounts**: only the project and config directories; never `$HOME` or the host Docker socket.
- **Not `--privileged`**: never expose all of `/proc/sys`; the local-network block fails closed; `dev` has no
  sudo; the files the host runs are read-only; `.git/config` stays writable (the user's call). Remote
  Control stays on by default: the user relies on it.
- **Containers are `--rm`, deliberately** (the user asked; keep it).
- **Run configs stay in the project's root `.run/`**; templates are `*.run.xml.template`, and this repo's own
  are in `.idea/runConfigurations/`. Never commit a `*.run.xml` here: consumers' IntelliJ would load it.
- **`~/.claude/skills` is a named volume**: directory renames in the project crash IntelliJ's `fsnotifier`.
- **Shell history** is appended per command, in `.claude-history/.sandbox-state/bash_history`.
- **Git settings** are a sanitised copy of the host's, never a mount, and without credentials.
- **The project is also mounted at its host path, and Claude runs there**; `/work` stays mounted, and
  `projects/<host key>` is a symlink to `projects/-work`.
- **No clipboard in the sandbox, by design** (X11 and Wayland would expose the host): Paste Image runs on the
  host, and a channel plugin delivers the image.
- **IntelliJ's terminal**: Claude's copy on select is off, it uses the classic renderer, and it runs behind a PTY
  relay (`steady-terminal.py`). `TERM` is `xterm-256color` or `xterm`, never the host's own value.
- **Commands are one line in the conversation** (a mod, `image/final/mods/quiet-tools`): Ctrl+O shows them in full.
- **The final image sets `LANG=C.UTF-8`**, unless the project image set one.
- **Claude's temp dir** is `.claude-history/.sandbox-state/tmp`, at its host path so that links open.
- **IDE context is a one-way relay**: the sandbox never gets the plugin's token or a route to it. Full IDE
  integration was rejected.
- **Browser sign-in is a relay too**: the host opens ONLY Claude Code's own sign-in URLs.
- **Shared skills are managed skills** (`image/final/skills/`): a new one needs a rule in `rules/CLAUDE.md`, or a line in the
  entrypoint's note if it is only about the sandbox, not a step in `add_release_content`. `token-usage.py`'s `PRICES` table is by hand: add new models.
- **History retention** is `SANDBOX_HISTORY_DAYS` (default 14), validated on the host.

## The project template (this repo is responsible for it)

[zodac/project-template](https://github.com/zodac/project-template) (checked out beside this repo, as `../project-template`) is the
GitHub template for new `zodac` repositories. For now it is maintained from here:

- **A new project starts from the template where possible**, rather than from an empty repository and a manual `init`.
- **A substantial change to ai-sandbox must be reflected in the template**, in the same piece of work: anything that changes what `init`
  writes, the layout of a consuming project, the `sandbox.sh` commands its docs or scripts name, or the
  examples its `CLAUDE.md` points to. If nothing there needs to change, say so in the summary. It pins a release tag, so a change that
  needs the new release goes in once that is published.
- It holds a committed copy of `init`'s output. On the first push of a repository created from it,
  `.github/workflows/setup_new_repository.yml` runs `.github/scripts/setup_new_repository.sh`: submodules to their newest tags, that output
  deleted and `init` run again, the name filled in, then both files removed. So `init` must keep working with no terminal, and with a
  `.claude/CLAUDE.md` that already has the rules import.
- Its lint gate and version updater are the shared ones of `code-quality-config`, with nothing particular to it, so a new repository has both
  from its first day. They detect what the project contains by themselves.
- It and LANCensus have SHA-256 commit IDs, and their submodules SHA-1. git 2.56 refuses to `add` a submodule there whose version changed, so
  their workflows (`git submodule foreach ... | git update-index --index-info`) write it to the index themselves. Not needed any more once
  every repository has SHA-256.

## Read when needed

In `.claude/reference/`, not imported, to keep every session small:

- `migrating.md`: moving a project from its own `sandbox/` directory to ai-sandbox (Spring Boot is left), and the host clean-up still pending.
  Read it before migrating a project.
- `gotchas.md`: traps already met. Read it before you run `sandbox.sh` in another project, test a launch or `init`, use `SANDBOX_RUN_ARGS`,
  source an update script to test it, or when something fails for no clear reason. Add new ones there.

## Working rules

- Don't commit unless asked.
- **Hand over before a long break**: Claude's cache is lost after about an hour idle, and continuing a long
  session then pays for all of it again. When the user says they are stopping for a while, or asks for a
  handover, end with a short note to paste into a fresh session: the goal, what is done, what is uncommitted
  or untested, the next step, and the files that matter.
- Work directly on `master` (organisation rule 1: never a feature branch); finished work stays there,
  ready for review.
- Keep the existing scripts' style: `set -euo pipefail`, heavily commented "why" explanations,
  `[sandbox]`/`[setup]` log prefixes, guarded/idempotent setup steps.
- **Never stop, replace or kill another project's sandbox.** The user may have a live Claude session
  in it, and a launch of the same checkout replaces it without asking (this happened to Tracker Profiles
  on 2026-11-14 - see the `update` entry in `.claude/reference/gotchas.md`). So, in any project other than a scratch one you made:
    - Run only the commands that never launch or stop: `init`, `build`, `update-versions`, and `update` once
      `git -C <project>/ai-sandbox describe --tags` shows 1.1.0 or newer. Anything else - no command,
      `continue`, `resume`, `shell`, `run`, `attach`, `stop`, `prune`, or a command the submodule's
      version doesn't have (before 1.3.0, `sandbox.sh` launches with an unknown word as the command) - needs the user's
      explicit go-ahead for that project, after you've said what it will do.
    - Before any `sandbox.sh` call there, check `docker ps --format '{{.Names}}' | grep sandbox`; if the
      project's sandbox is running, say so before going further.
    - Never `docker stop`/`kill`/`rm` a `*-sandbox` container, or delete its volumes, unless you created it.
    - Test launches belong in a scratch project in the scratchpad (`PROJECT_DIR=<scratch>`), whose
      container and volumes you clean up afterwards.

# ai-sandbox

@../rules/CLAUDE.md

A reusable, disposable Docker sandbox for running AI agents (mostly Claude Code with
`--dangerously-skip-permissions`) against a project, isolated from the host. A project consumes this
repo as a **git submodule** and launches the sandbox from IntelliJ (no extra plugins) with a Shell
Script run configuration pointing at `$PROJECT_DIR$/ai-sandbox/sandbox.sh`.

## Status

Released as `1.0.0` (2026-10-29). **DiceFive is migrated** (its commit `3ac5e510`), and so is **Diurnal**
(2026-11-06); Home Theatre and Spring Boot are not yet - the user will ask to continue later (see
*Remaining migrations* below).
Origin: <https://github.com/zodac/ai-sandbox>. Repo map:

- `sandbox.sh` - the host launcher (all commands). `init` sets a project up, ONCE. `update` is the only
  way to a new release: it moves the submodule to the newest tag and exec's that version's
  `init --update` (`add_release_content`), which adds the release's new settings and never overwrites the
  project's files - except the run configs, which it syncs to the release (adds, overwrites, removes any
  `.run/Claude Sandbox*.run.xml` the release no longer has; from 1.3.0) and removes every other
  `Claude Sandbox` config IntelliJ could load instead of them (see *Gotchas*).
  So a release's migrations belong in `add_release_content`, idempotent; one that must change
  an existing file is a step of its own there. `init` on a set-up project (`sandbox.conf` exists) fails
  and suggests `update`; the `update` of 1.2.2 and older exec's the new release's plain `init`, so that
  upgrade ends in the error, with the submodule moved, and a second `update` adds the content.
- `host/` - what runs on the host besides the launcher (`ide-relay.py`, see *IDE context*; `login-relay.py`, see
  *Browser sign-in*).
- `image/base/` - the shared base image; `image/final/` - Claude Code + entrypoint/launch/setup.
- `templates/` - what `init` copies (`configuration/`, once) and `update` adds when new (the IntelliJ `run/` configs).
- `rules/CLAUDE.md` - the organisation rules every consuming project shares. `init` adds an import of it
  to the project's `CLAUDE.md` (`@../ai-sandbox/...` from `.claude/CLAUDE.md`, because an import path is
  relative to the file holding it, and an unresolved one is dropped silently). `init` also sets
  `"attribution": false` in the project's `.claude/settings.json` and registers the guards in
  `rules/hooks/` (today `guard-git-branch.sh`, rule 1) as `"$CLAUDE_PROJECT_DIR"/<submodule>/rules/hooks/...`
  PreToolUse hooks; `setup.sh` runs `rules/hooks/tests/` on every open and warns about an unregistered
  one. This repo imports its working-tree copy (above) and has the same settings.
- `ai-sandbox-configuration/`, `.idea/runConfigurations/` - this repo is **its own sandbox**, running its
  working tree (`self_hosted` in `sandbox.sh`: a config dir of its own and no superproject → `PROJECT_DIR`
  is the repo). Not a self-submodule: every tag would gitlink the previous one, nesting a copy per release
  under any consumer that clones `--recursive`. `init` refuses here; its outputs are committed by hand (the
  run configurations are the templates with `@SANDBOX_DIR@/` removed, in `.idea/runConfigurations/` -
  never `.run/`, see *Run configs* below). A broken edit to `image/` or `sandbox.sh` breaks this sandbox
  too - fix it from the host.
- `examples/android-gradle` (from DiceFive) and `examples/java-maven` (from Diurnal) - complete
  project configurations, both built and verified.
- `code-quality-config/` - a submodule (pinned to a tag, like in DiceFive/Diurnal) holding the shared lint
  rules; `.github/scripts/lint_{workflows,shell_scripts,dockerfiles,markdown}.sh` (ported from DiceFive) run
  each linter from an image pinned in the script; Publish's `lint` job runs all four before it tags (so a
  docs-only push is never linted in CI). Run them before handing work back.
- `VERSION` + `.github/workflows/publish.yml` - every push to `master` is built, tagged X.Y.Z and released,
  then VERSION is bumped (same mechanism as code-quality-config). Consuming projects pin a tag, never a
  branch. `.github/scripts/update_dependency_versions.sh` bumps every pin here (the Dockerfiles,
  the GitHub Actions, the lint images and code-quality-config; `sandbox.sh update-versions` runs its
  `--dockerfiles` mode for a project);
  `.github/workflows/monthly_version_update.yml` runs it
  monthly (via the org's GitHub App token, so its push can touch workflows and triggers Publish): a dead Debian
  pin breaks a clean build.

The four `sandbox-*/` directories in the repo root are the per-project sandboxes this repo replaces -
reference material only (git-ignored), to be deleted once everything has been migrated:

- `sandbox-dicefive/` - the best/newest: bind-mounted `.claude-history`, host timezone, Claude version
  label fallback, Android SDK/NDK/emulator. Treat its scripts as the canonical behaviour.
- `sandbox-diurnal/` - JDK 26 + Maven, port `8071:8081`, npm + Playwright setup steps.
- `sandbox-home_theatre/` - like diurnal, plus `update_versions.sh` (the pin-bump script).
- `sandbox-sping_boot/` - the oldest copy.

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

- **Three-layer image**: shared base → the project's Dockerfile → a thin final layer with Claude Code and
  the scripts. Downloads belong in their own build stages.
- **Base stays minimal**: toolchains and Playwright belong in each project's own Dockerfile.
- **Version pins** keep the `# BEGIN DEBIAN PACKAGES` / `# END DEBIAN PACKAGES` shape the update scripts need.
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
- **The final image sets `LANG=C.UTF-8`**, unless the project image set one.
- **Claude's temp dir** is `.claude-history/.sandbox-state/tmp`, at its host path so that links open.
- **IDE context is a one-way relay**: the sandbox never gets the plugin's token or a route to it. Full IDE
  integration was rejected.
- **Browser sign-in is a relay too**: the host opens ONLY Claude Code's own sign-in URLs.
- **Shared skills are managed skills** (`image/final/skills/`): a new one needs a rule in `rules/CLAUDE.md`, not a
  step in `add_release_content`. `token-usage.py`'s `PRICES` table is by hand: add new models.
- **History retention** is `SANDBOX_HISTORY_DAYS` (default 14), validated on the host.

## The project template (this repo is responsible for it)

[zodac/project-template](https://github.com/zodac/project-template) (checked out beside this repo, as `../project-template`) is the
GitHub template for new `zodac` repositories. For now it is maintained from here:

- **A new project starts from the template where possible**, rather than from an empty repository and a manual `init`.
- **A substantial change to ai-sandbox must be reflected in the template**, in the same piece of work: anything that changes what `init`
  writes, the layout of a consuming project, the `sandbox.sh` commands its docs or scripts name, the shared `lint_*.sh` scripts, or the
  examples its `CLAUDE.md` points to. If nothing there needs to change, say so in the summary. It pins a release tag, so a change that
  needs the new release goes in once that is published.
- It holds a committed copy of `init`'s output. On the first push of a repository created from it,
  `.github/workflows/setup_new_repository.yml` runs `.github/scripts/setup_new_repository.sh`: submodules to their newest tags, that output
  deleted and `init` run again, the name filled in, then both files removed. So `init` must keep working with no terminal, and with a
  `.claude/CLAUDE.md` that already has the rules import.
- It has no `update_dependency_versions.sh` on purpose (the user may align all the projects' scripts later): its monthly workflow does
  nothing until a repository adds one.

## Migrating a project (the DiceFive playbook)

Work in the project's working tree; the user reviews and commits (or asks for the commit - use the
project's own commit skill/conventions; DiceFive's default branch is `main`, not `master`).

1. `git submodule add https://github.com/zodac/ai-sandbox.git ai-sandbox`, check out the newest **tag**,
   then `ai-sandbox/sandbox.sh init`.
2. **Port** `sandbox/Dockerfile` into `ai-sandbox-configuration/Dockerfile` - a real port, not a copy (the
   user's first attempt was a verbatim copy, which fails: it COPYs entrypoint/launch/setup.sh and
   daemon.json that no longer exist there). Add `ARG BASE_IMAGE`; runtime `FROM ${BASE_IMAGE}`; a
   Playwright stage becomes `FROM ${BASE_IMAGE} AS playwright-deps` (drop its node COPY and bootstrap
   apt); delete everything the base/final layers own (node stage, apt-cache config, bootstrap packages,
   user creation, daemon.json, Docker repo+engine, Claude install + LABEL, script COPYs, WORKDIR,
   HEALTHCHECK, ENTRYPOINT); trim ENV (no DEBIAN_FRONTEND/CLAUDE_CONFIG_DIR/DISABLE_AUTOUPDATER/npm path;
   PATH ends `:${PATH}`) and the tooling apt block (drop what the base has). **Keep the project's
   comments** - its update script may refer to them (DiceFive's JDK 26 note, the `JDK 25  —` stage label).
   Lint with the project's own hadolint config (`code-quality-config/docker/.hadolint.yaml`).
3. Populate `sandbox.conf` from the old `sandbox.sh` (ports, cache volumes) and `setup.sh` (npm dirs);
   move project-specific entrypoint/setup logic into `entrypoint.d/` / `setup.d/`, helpers into `bin/`.
4. History: **stop the old sandbox first**, then `rsync -a --delete sandbox/.claude-history/
   ai-sandbox-configuration/.claude-history/`. Transcripts resume because the old sandboxes ran in
   `/work` too, and `launch.sh` links the host path's key to `projects/-work`. Then `git rm -r sandbox` +
   `rm -rf sandbox` (the ignored history is unrecoverable - confirm).
5. Rewrite every `sandbox/` reference outside it (`grep -rIlP '(?<![-\w])sandbox/'`): functional ones
   first (CI workflows, scripts reading the Dockerfile), then docs/comments. Re-read prose for claims that
   are no longer true (e.g. "entrypoint forwards X because sudo strips the environment" - setpriv keeps
   it now). Re-check markdown table alignment after path changes (markdownlint).
6. The project's own update script: new paths; drop its Node section (the base owns Node); its Debian
   release follows the base (`ai-sandbox/image/base/Dockerfile`) and the apt updater must map
   `FROM ${BASE_IMAGE}` to that Debian release; move the `ai-sandbox` submodule to its newest X.Y.Z tag
   (DiceFive's generic `update_submodule_tag`) **before** the Debian sync. Test functions by sourcing the
   script with its entry point cut off, against a temp copy of the Dockerfile.
7. Old IntelliJ run configs live in `.idea/workspace.xml` and duplicate the new `.run/` names - remove
   them, but if the project is open IntelliJ rewrites workspace.xml from memory, so tell the user to check
   Run → Edit Configurations.
8. Verify: run the project's lint scripts; launch; check toolchains, hooks, `continue`/`resume` see the
   real sessions; the user tests the IntelliJ configs.

## Remaining migrations

Both are on `master` and still have a `sandbox/` directory. Start from `examples/java-maven`.

- **Home Theatre** - like Diurnal (no port); its `sandbox/update_versions.sh` is replaced by
  `ai-sandbox/sandbox.sh update-versions`. References in `.claude/CLAUDE.md`,
  `.claude/reference/{deployment-topology,no-personal-info}.md`, `.claude/hooks/tests/run-hook-tests.sh`.
  Its old sandbox kept `~/.claude` in a named volume (`home_theatre-sandbox-claude`), not a directory -
  copy it out of the volume (`docker run --rm -v <vol>:/from -v <dir>:/to ... cp -a /from/. /to/`).
- **Spring Boot template** (`spring-boot-template/`) - the oldest copy; port `8071:8081`. Its sandbox.sh
  names a `~/.claude` volume too, but none exists on this host (2026-10-29), so there is no history to
  carry over. References only in `.dockerignore`.

## Host clean-up still pending (offered, not done)

- Copy the old `dicefive-sandbox-gradle` (26 GB) and `-m2` volumes into `dicefive-b071d2-sandbox-*`, then
  delete the old `dicefive-sandbox-*` volumes (incl. `-claude`) and the `dicefive-sandbox` image (11.9 GB).
- Delete the test leftovers: `bare-project-*`, `android-project-*`, `maven-project-*` images and volumes.
- Once all projects are migrated: delete the `sandbox-*/` reference dirs here and their `.gitignore` line.

## Gotchas learned

- On this host `diff` is aliased to `git diff --word-diff`: use `command diff` for real file diffs. `env` is
  aliased to `env | sort` too: use `command env` to run something with extra variables.
- `COPY --chmod=0644 f /new/dir/f` applies the mode to the directory it creates too, making it
  untraversable - copy into an existing directory.
- `cmd || warn "... $(basename x) ... $?"` reports 0: the command substitution resets `$?`. Capture
  `status=$?` first.
- A submodule is a gitlink: `git status` shows it as `new file: ai-sandbox`, which is expected.
- The publish workflow tags the "Prepare next version" bump commit (as in code-quality-config).
- Cache volume names changed with the path-hashed naming, so a migrated project's first Gradle/Maven run
  re-downloads unless the old volumes are copied across.
- npm in the base's Node skips Claude Code's postinstall script ("not yet covered by allowScripts"); Claude
  works regardless (same as the pre-migration images) - watch it if a Claude release starts needing it.
- **A commit message needs a blank line after its subject.** `255a2c5` (the 1.2.0 feature commit) was
  written as `git commit -F -` with the body straight under the subject, so git folded the whole message
  into one subject line - and the release, being on `master` already, could not be fixed without
  rewriting a pushed commit and tag. Check `git log -1 --format=%s` before pushing.
- **`sandbox.sh update` only exists from 1.1.0.** In a project still on 1.0.x, `ai-sandbox/sandbox.sh
  update` is not a command but a LAUNCH (running `update` in the sandbox): it rebuilds the image and
  REPLACES the project's running sandbox, killing any session in it, before failing with
  `exec: update: not found`. Check the submodule's tag first; from 1.0.x, move it by hand (`git -C
  ai-sandbox checkout refs/tags/X.Y.Z`) and run the new `init`.
- **Sourcing a project's update script to test one function: cut it at its entry point**, found by name
  (`# ── Entry point`), never at a guessed call further down. Diurnal's update calls begin right after
  that marker, so a cut at a later call ran its Java/Maven/Node updates against the real working tree.
- **A scratch project inside a project breaks its run configs.** Claude's scratchpad is in the project tree
  (`.claude-history/.sandbox-state/tmp`), and IntelliJ loads a `*.run.xml` from anywhere in it: a scratch
  `init` test's `.run/` shadowed this repo's configs after an IDE restart ("Shell script not found",
  2026-11-22). `sandbox.sh` now deletes `*.run.xml` there at shutdown (`remove_scratch_run_configs`, from the
  teardown trap and `stop`). Still, delete a scratch project when its test is done. Diurnal and Home Theatre
  had the other kind: a hand-made `Claude Sandbox` config in `.idea/workspace.xml` still pointing at the
  deleted `sandbox/sandbox.sh`. From 1.3.0, `init`/`update` remove both (`remove_shadowing_run_configs`): any
  `Claude Sandbox*.run.xml` outside the root `.run/`, `.idea/runConfigurations/Claude_Sandbox*.xml`, and the
  `Claude Sandbox*` Shell Script configurations in `workspace.xml` (backup: `workspace.xml.before-ai-sandbox`).
- **Never test `--network host` (`SANDBOX_RUN_ARGS`).** With the host's network namespace and NET_ADMIN, the
  nested dockerd re-addressed the HOST's docker0 (172.16.0.1/20 from `/etc/docker/daemon.json`'s pools →
  172.17.0.1/16) and added a NAT rule to match, cutting every default-bridge container - Tracker
  Profiles' live sandbox included - off the network (2026-11-22; repaired by hand from a host-network
  container: address back, stray masquerade rule deleted). `sandbox.sh` now refuses `--network host`.
- An identical project Dockerfile reuses the host's build cache wholesale (DiceFive's port built in ~5s
  after the example was built), so test builds of real projects are cheap once one variant is cached.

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
  on 2026-11-14 - see the `update` gotcha above). So, in any project other than a scratch one you made:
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

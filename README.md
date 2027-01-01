# ai-sandbox

A disposable Docker container for running **Claude Code with `--dangerously-skip-permissions`** (or
any other agent) against a project, isolated from the host machine. A project includes this repo as a
**git submodule**, describes what it needs in a directory of its own beside it, and launches it from
IntelliJ with a plain Shell Script run configuration.

```text
<project>/
├── ai-sandbox/                    ← this repo, as a git submodule (never edited per project)
├── ai-sandbox-configuration/      ← the project's sandbox settings (committed)
│   ├── sandbox.conf               ← runtime settings: ports, cache volumes, env, ...
│   ├── Dockerfile                 ← optional: FROM ${BASE_IMAGE} + the project's toolchains
│   ├── setup.d/*.sh               ← optional: per-open setup steps, run as `dev`
│   ├── entrypoint.d/*.sh          ← optional: start-up hooks, run as root
│   ├── bin/                       ← optional: helper scripts, on the sandbox's PATH
│   ├── .dockerignore              ← keeps .claude-history out of the image build
│   └── .claude-history/           ← Claude's ~/.claude (auth, transcripts, memory) - ignores itself
├── .claude/settings.json          ← gets "attribution": false + the org's hook guards from init (committed)
├── CLAUDE.md or .claude/CLAUDE.md ← the project's rules; init adds the import of the organisation rules
└── .run/*.run.xml                 ← the IntelliJ run configurations (committed)
```

## Quick start

```bash
cd <project>
git submodule add https://github.com/zodac/ai-sandbox.git ai-sandbox
ai-sandbox/sandbox.sh init      # once: creates ai-sandbox-configuration/ (with empty bin/, entrypoint.d/, setup.d/) and .run/ - never overwrites
```

`init` is a one-time step for a project that is starting to use ai-sandbox; after that, `update` keeps
it current (see [Upgrading a project](#upgrading-a-project)). It also imports the
[organisation rules](#organisation-rules-claudemd) into the project's `CLAUDE.md` and sets
`"attribution": false` and the organisation's hook guards in `.claude/settings.json`.

Then edit `ai-sandbox-configuration/sandbox.conf` (and its `Dockerfile` if the project needs a JDK,
Maven, an Android SDK, ...). [`examples/`](examples) has complete configurations to start from:

| Example                                      | Taken from | Adds                                                                                     |
| -------------------------------------------- | ---------- | ---------------------------------------------------------------------------------------- |
| [`android-gradle`](examples/android-gradle)  | DiceFive   | JDK 25, Android SDK/NDK/emulator (`emulator.sh`), ImageMagick 7, ffmpeg, Playwright libs |
| [`java-maven`](examples/java-maven)          | Diurnal    | JDK 26, Maven, Playwright libs + browser, ImageMagick/librsvg/optipng, port 8071         |

In IntelliJ, the run configurations appear on their own (`.run/` is loaded without any plugin):

| Run configuration                | Does                                                                     |
| -------------------------------- | ------------------------------------------------------------------------ |
| `Claude Sandbox`                 | a fresh interactive Claude session                                       |
| `Claude Sandbox (Continue Last)` | `claude --continue`: the most recent session                             |
| `Claude Sandbox (Resume Any)`    | `claude --resume`: pick a previous session from a list                   |
| `Claude Sandbox (Shell)`         | a bash shell instead of Claude                                           |
| `Claude Sandbox (Attach Shell)`  | a second shell in the sandbox that is already running                    |
| `Claude Sandbox (New Session)`   | another Claude session in the sandbox that is already running            |
| `Claude Sandbox (Stop)`          | stop and remove the running sandbox (the closest thing to a Stop button) |
| `Claude Sandbox (Paste Image)`   | hand the clipboard's image to Claude (see *Pasting an image* below)      |

They reference the launcher only as `$PROJECT_DIR$/ai-sandbox/sandbox.sh`, so they hold no host path
and are safe to commit. All but `Stop` have **Execute in the terminal** ticked: Claude's TUI needs a
real PTY, and without one `sandbox.sh` falls back to non-interactive mode (`Paste Image` runs there so
it sits beside the running sandbox). `sandbox.sh update` keeps them in line with the release: it
overwrites a changed one and deletes one the release no longer has, so don't edit them, and don't give
a project's own configurations a name starting with `Claude Sandbox`.

**Repeated messages.** Claude can't erase what has scrolled off the screen, so each resize of its terminal
leaves another copy of the last messages in the scrollback, and a tool window collapsed to a few rows
while Claude works fills it with them. So in IntelliJ's terminal, Claude's output is held while the
terminal is being resized or is under 10 rows high, and appears once it is bigger again, or when you press
a key if it has at least 7 rows (`image/final/steady-terminal.py`). Claude keeps working meanwhile. The terminal is then
erased and the conversation (its last 5,000 lines) written again, once. So what was in it before Claude started is gone after the
first resize, and the view jumps to the end. `SANDBOX_STEADY_TERMINAL=false` turns this off.

**Quiet commands.** Each command Claude runs is one line in the conversation, its description, without its output, so that Claude's own
messages are easy to find. **Ctrl+O** shows everything in full, and hides it again. A failed command always shows its error, and edits and
questions look as usual. `SANDBOX_QUIET_COMMANDS=false` turns this off. It is a mod in the image (`image/final/mods/quiet-tools`).

**Pasting an image.** Ctrl+V of a screenshot doesn't work in the sandbox: Claude reads the clipboard
itself, and the sandbox is deliberately given no access to the host's display (that would let it log
keystrokes or read every password you copy). Instead, copy the screenshot, run
`Claude Sandbox (Paste Image)` (`sandbox.sh paste-image`). It saves the clipboard's image into Claude's
temporary directory, which the sandbox can see, and the running Claude session picks it up by itself
within a second (a Claude Code *channel*, `image/final/paste-channel.mjs`) and answers with one line,
asking what you want done with it; it reads the image once you say. That is one short turn per paste,
and nothing otherwise. `SANDBOX_PASTE_CHANNEL=false` turns the channel off. The clipboard then holds the image's path, so
Ctrl+V in Claude works too. It runs on the host (wl-paste or
xclip on Linux, osascript on macOS, PowerShell on Windows) and never touches the sandbox. For a
keyboard shortcut, add it as an IntelliJ External Tool (*Settings → Tools → External Tools*: program
`$ProjectFileDir$/ai-sandbox/sandbox.sh`, arguments `paste-image`, working directory
`$ProjectFileDir$`) and bind it under *Keymap → External Tools*.

## Organisation rules (CLAUDE.md)

[`rules/CLAUDE.md`](rules/CLAUDE.md) holds the rules every ai-sandbox project shares. A project doesn't
copy them: its own `CLAUDE.md` imports the file, so moving the submodule to a newer tag updates the rules
too. The project's own rules stay in its `CLAUDE.md`, under the import. `init` adds the import line (and
`update` adds it to a project that lacks it):

| Project file                            | Import line                       |
| --------------------------------------- | --------------------------------- |
| `CLAUDE.md` (used if it exists)         | `@ai-sandbox/rules/CLAUDE.md`     |
| `.claude/CLAUDE.md` (created if needed) | `@../ai-sandbox/rules/CLAUDE.md`  |

An import path is relative to the file that contains it, hence the `../`. Claude ignores an import it
can't resolve without any warning, so check with `/memory` that `rules/CLAUDE.md` is listed. The rules
also apply when Claude runs on the host, not just in the sandbox.

`init` also sets `"attribution": false` in the project's `.claude/settings.json` (merged with `jq` when
the host has it), which drops Claude's commit trailers and PR footer. Releases of Claude Code older
than the boolean form reject it; they accept `{"commit": "", "pr": ""}` instead.

It also registers the organisation's PreToolUse guards from [`rules/hooks/`](rules/hooks), which enforce
the rules rather than state them - today [`guard-git-branch.sh`](rules/hooks/guard-git-branch.sh), which
blocks a command that creates a git branch (rule 1). The command is
`"$CLAUDE_PROJECT_DIR"/ai-sandbox/rules/hooks/guard-git-branch.sh`, so it applies on the host too, and a
fix reaches the project with its next tag. Each sandbox open runs their tests and warns if one is not
registered. The hooks need `jq` wherever Claude runs.

## Configuring it with Claude

Ask Claude to publish a port, add a tool or explain a setting. The `sandbox-config` skill, in the image, tells it where each change goes and
which section of this README to read, so none of this is loaded until it is needed. `sandbox.conf` is read-only in a session, so Claude shows
you the lines to change there.

## Token usage

Ask Claude where the project's tokens go, or type `/token-usage` (`/token-usage 7` for the last 7 days, or a
session id for one session). It reports what costs the most - cache writes, long sessions, noisy commands,
instruction files - and suggests what to change, without changing anything. The skill is in the image
([`image/final/skills/`](image/final/skills)), so every project has it from its first launch after an `update`, and
rule 5 of the organisation rules tells Claude when to use it.

A script, [`token-usage.py`](image/final/token-usage.py), does the counting, so the transcripts never enter Claude's
context. It also runs without Claude: `ai-sandbox/sandbox.sh attach sandbox-token-usage.py --days 7`. It covers this
project's history only, which goes back `SANDBOX_HISTORY_DAYS`. Its costs are at the API's list prices, for comparing:
not what a subscription is charged.

## Commands

```bash
ai-sandbox/sandbox.sh                  # interactive Claude session (--dangerously-skip-permissions)
ai-sandbox/sandbox.sh continue         # ... continuing the last session
ai-sandbox/sandbox.sh resume           # ... choosing a previous session
ai-sandbox/sandbox.sh shell            # a bash shell instead
ai-sandbox/sandbox.sh run <cmd...>     # an arbitrary command (e.g. `run mvn -v`)
ai-sandbox/sandbox.sh attach [cmd...]  # another shell (or command) in the RUNNING sandbox
ai-sandbox/sandbox.sh claude           # another Claude session in the RUNNING sandbox (see Independence)
ai-sandbox/sandbox.sh build            # (re)build the image; a launch does when anything it is built from changed
ai-sandbox/sandbox.sh stop             # stop & remove a running sandbox
ai-sandbox/sandbox.sh prune            # reclaim disk in the nested docker (see Persistence)
ai-sandbox/sandbox.sh paste-image      # the clipboard's image, for Claude (see Pasting an image)
ai-sandbox/sandbox.sh init             # once, for a new project: scaffold ai-sandbox-configuration/ and .run/
ai-sandbox/sandbox.sh update [X.Y.Z]   # upgrade: submodule -> newest (or given) tag, plus what it adds
ai-sandbox/sandbox.sh update-versions  # bump the version pins in the base + project Dockerfiles
ai-sandbox/sandbox.sh update-versions --project-only  # ... the project's alone, leaving the submodule clean
ai-sandbox/sandbox.sh update-versions --project-only --packages-only  # ... its Debian packages alone
```

Any other word is refused with this list (from 1.3.0): a typo used to launch, replacing the running
sandbox. A command for the sandbox goes after `run`. A launch prints where the published ports
(`SANDBOX_PORTS`) are on the host, and `attach` does too.

`continue` and `resume` are shorthands for `run claude --dangerously-skip-permissions --continue` /
`--resume`; the long forms still work. The transcripts they resume from live in
`ai-sandbox-configuration/.claude-history/`, which survives every restart. Claude finds them by the
directory it runs in: the project's host path (see *Host paths* under Persistence), linked at each
launch to the sessions of earlier launches, which ran in `/work`.

## Why this is safe

- **Only the project directory is mounted** (→ `/work` and its own host path, plus its configuration
  again at `/opt/ai-sandbox/config`). No `$HOME`, no SSH keys, no other projects are visible to the agent. The
  one thing copied in from the host's home is a sanitised git config (see *Notes*).
- **The host Docker socket is NOT mounted.** The sandbox runs its *own* nested Docker daemon, so any
  container a session spins up lives and dies *inside* the sandbox.
- **Runs as a non-root user** (`dev`, matching your host UID/GID) so files written under `/work` stay
  owned by you. (Claude also refuses `--dangerously-skip-permissions` as root.) **`dev` has no sudo**
  unless `SANDBOX_SUDO=true`: root's work (the firewall, opening `SANDBOX_DEVICES` to `dev`) is done by
  the entrypoint at start, as in Anthropic's reference devcontainer. Install tools in the project's
  Dockerfile instead (a `sudo` in a session says so).
- **Not `--privileged`.** The nested daemon gets only what it needs: `CAP_SYS_ADMIN`, `CAP_NET_ADMIN` and
  `CAP_SYS_PTRACE` (to set up a nested container whose user is not root), seccomp and AppArmor off, and a
  cgroup namespace of its own; the entrypoint makes this container's cgroup tree and `/proc/sys/net`
  writable, and nothing else in `/proc/sys`. So no host device is visible but the ones `SANDBOX_DEVICES`
  names (`--privileged` showed it the raw disks too), and the sandbox cannot load kernel modules, do raw
  I/O or set the host's clock.
- **The host's local network is blocked, fail-closed** (`SANDBOX_BLOCK_LOCAL_NETWORK`): new connections from the
  sandbox, or from its nested containers, to private, link-local (cloud metadata), CGNAT/Tailscale and
  multicast addresses, and to the Docker gateway (the host itself), are refused. The internet, DNS and
  the sandbox's own nested containers stay reachable, and `SANDBOX_LOCAL_NETWORK_ALLOW` lets named
  addresses through. The entrypoint tests the block (by the rules' own counter) and refuses to start the
  sandbox if it cannot load it or the test fails. **Published ports are on the host's loopback** unless `SANDBOX_PORTS` names an
  address (`0.0.0.0:8071:8081` to publish to the LAN on purpose).
- **Limited processes:** `--pids-limit 32768` (`SANDBOX_PIDS_LIMIT`) by default, so a fork bomb or runaway
  test cannot exhaust the host's process table.
- **Pinned supply chain:** the base's `FROM` images are pinned by digest as well as tag, and Docker's APT
  signing key is checked against its published fingerprint before the engine is installed from it.
- **What this is NOT — read this before trusting the list above.** `CAP_SYS_ADMIN` without a user
  namespace still leaves root in the sandbox ways out to the host (a fresh `/proc` mount, for one), and
  root is still within reach: `dev` is in the nested daemon's `docker` group, and a
  `docker run --privileged` there is root over the sandbox. Root can remove the firewall and unmount the
  read-only files. **So these are guards against ACCIDENTS - a careless `rm -rf`, a runaway test,
  an agent with permissions skipped, a prompt-injected session probing the LAN - and good ones. They are
  NOT a security boundary against deliberately hostile code** (a malicious dependency or build script).
  Closing that gap means a runtime with user namespaces, such as
  [`sysbox-runc`](https://github.com/nestybox/sysbox), or a rootless nested daemon with no `sudo`.
- **Files the HOST runs are read-only in the sandbox** (`SANDBOX_PROTECTED_PATHS`). The project is
  mounted read-write, but some of it the host runs: the `ai-sandbox` submodule and `sandbox.conf` (sourced
  by the host's bash) at the next launch, `.git/hooks` (each submodule's too) in the host's git and
  IntelliJ, `.claude/settings*.json` and `.claude/hooks` in the host's Claude, `.idea/` and `.run/` in
  IntelliJ, `.vscode/` and `.envrc`. Each of those that exists is mounted read-only over itself. One that
  doesn't exist yet can still be created, and is reported when the sandbox shuts down. `.git/config`
  (each submodule's too) stays writable, since ordinary git work writes it (`git submodule init`,
  `git branch -u`); instead, the settings in it that make git run a program (`core.hooksPath`,
  `core.fsmonitor`, `core.pager`, filters, aliases, `include.path`, ...) are compared at shutdown, and any
  the session added or changed is reported. Anything else a person runs on the host later (a build
  script, a test, `CLAUDE.md`'s instructions to the host's Claude) is still the sandbox's to change:
  review it as before.
- **Claude is told about these limits.** The entrypoint writes a managed `CLAUDE.md`
  (`/etc/claude-code/CLAUDE.md`, which a session cannot change) listing the read-only paths, the missing
  sudo, the blocked local network and the published ports, so Claude tells you what to change instead
  of trying ways round them.

## Independence: one sandbox per checkout

Every docker name — container, image, hostname, cache volumes — is derived from the project
directory's name **plus a short hash of its full path** (e.g. `dicefive-1a2b3c-sandbox`), and Claude's
state is a directory inside the checkout. So different projects, and different checkouts of the same
project, never share anything: run as many as you like, each in its own IntelliJ window. The one
thing two sandboxes can still collide on is a published host port, which fails loudly.

**Relaunching the same checkout replaces its running sandbox.** Two copies would share `~/.claude`,
whose login state Claude rewrites in place, and used to take *both* down. So a launch from a terminal
(the IntelliJ run configurations included) first asks: **r**eplace it, start a **n**ew Claude session in it,
**a**ttach a shell to it, or **c**ancel (the default). A launch with no terminal, or with `SANDBOX_REPLACE=true`, replaces it without
asking. The new launch stops the old
container once its own image build is done (so the outgoing session stays usable throughout) and waits
for the name to free up. Each launcher tears down the container it started **by id**, never by name,
so a departing session can never stop the one that replaced it. For a second shell in the same
sandbox, use `attach`.

**Two Claude sessions in one checkout** (say, on separate modules): `sandbox.sh claude`, the
`Claude Sandbox (New Session)` run configuration, or **n** at the question above starts another one in the
running sandbox. Arguments go to Claude (`sandbox.sh claude --resume`).

- Both work on the same files, git index and nested Docker, so give them separate areas. Claude is told to
  commit only the paths it changed. Two builds of the same module, or two servers on one port, still clash.
- The sandbox stays up until the **last** session ends. After `/exit` in the first one, keep its tab open:
  closing that tab (or `Claude Sandbox (Stop)`) ends them all. Closing any other ends only itself.
- A pasted image goes to every session, as does the selection in the IDE. A file sent to Claude from the IDE
  goes to the session you last prompted.
- Don't resume a session that is still open in the other tab.

For work that overlaps, use a second clone instead: it gets a sandbox of its own.

## The image: its layers

| Layer       | Image                       | From                                  | Holds                                                                      |
| ----------- | --------------------------- | ------------------------------------- | -------------------------------------------------------------------------- |
| 1. base     | `ai-sandbox-base:<hash>`    | [`image/base/`](image/base)           | Debian 13, nested Docker, Node, git, gh, jq, python3, sudo, the `dev` user |
| 2. optional | `ai-sandbox-<layer>:<hash>` | [`image/layers/`](image/layers)       | toolchains that several projects need, chosen with `SANDBOX_LAYERS`        |
| 3. project  | `<name>-sandbox-project`    | `ai-sandbox-configuration/Dockerfile` | the project's own toolchains (optional)                                    |
| 4. final    | `<name>-sandbox`            | [`image/final/`](image/final)         | Claude Code (pinned to the latest release) + the sandbox scripts           |

- **The base is shared.** Its tag is a hash of `image/base/` and your UID/GID, so every project on
  the same submodule commit uses one image, and it is never rebuilt once it exists. It stays minimal
  on purpose: anything only some projects use belongs in an optional layer if several need the same (the Android SDK,
  Playwright's libraries), or else in that project's Dockerfile (a JDK, Maven, fonttools, ...).
- **Claude Code is on top**, so its near-daily releases rebuild one thin layer, never a project's
  (possibly 10 GB) toolchains. `sandbox.sh` reads the latest version from the npm registry and passes
  it as a build arg: the container is `--rm`, so a runtime self-update would land in a layer teardown
  deletes (and an unpinned install is a cache hit that never moves). Offline, it reuses the version the
  existing image records in its `net.zodac.sandbox.claude-code-version` label.
- **A launch always rebuilds first** — Docker's layer cache makes that a near-instant no-op when
  nothing changed.

### Optional layers

`SANDBOX_LAYERS` in `sandbox.conf` names the shared layers that a project's Dockerfile is built on (`"android playwright"`). A project that
names none is built straight on the base.

| Layer        | Adds                                                                                                                | Versions that the project sets                                              |
| ------------ | ------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| `android`    | the Android SDK and NDK, the emulator with a virtual device (`emulator.sh start`), ImageMagick 7 (`magick`); ~10 GB | `ANDROID_PLATFORM`, `ANDROID_BUILD_TOOLS`, `ANDROID_NDK` and `EMULATOR_API` |
| `playwright` | the system libraries of Playwright's Chromium (not the browser, which setup downloads)                              | `PLAYWRIGHT_VERSION`                                                        |

- **The project sets the versions that must match its code**, as an `ARG` each in its own Dockerfile, above the first `FROM`:
  `ARG ANDROID_NDK=30.0.16248370`. `sandbox.sh` reads them there and passes them to the layer, and the build stops if one is missing. So a
  project's own update can prove a new version before it is used. The same name in `SANDBOX_BUILD_ARGS` wins, for a version that
  `sandbox.conf` reads out of a lockfile. [`android-gradle`](examples/android-gradle/Dockerfile) shows them all, with what each must match.
- What no app depends on (the Android command line tools, ImageMagick) is pinned in the layer, and moves with ai-sandbox.
- **Projects with the same versions share the image**, like the base: its tag is a hash of all that it is built from.
- The emulator needs `SANDBOX_DEVICES="/dev/kvm"`. A JDK is not in the layer, as it must follow the project's Gradle toolchain.

### Writing a project Dockerfile

Start from [`templates/configuration/Dockerfile`](templates/configuration/Dockerfile) or an example.

- Begin with `ARG BASE_IMAGE=ai-sandbox-base:unset` (`sandbox.sh` always passes the real one; without a
  default Docker warns) and build the runtime stage `FROM ${BASE_IMAGE}`. The configuration
  directory is the build context, so it can `COPY` its own files.
- **A download of any size goes in a build stage of its own** and is `COPY`'d in near the top. A
  changed base (a pin bump here) re-runs the project's layers, but then only as local copies from the
  cached stages, never as fresh downloads.
- **Pin every version**, and keep apt packages in `# BEGIN DEBIAN PACKAGES` / `# END DEBIAN PACKAGES`
  blocks (one `name="version" \` per line, both `--mount` flags on the `RUN` line): that is the shape
  `update-versions` - and most projects' own update scripts - rely on.
- Stay root (the default). Anything that must run as the sandbox user uses `runuser -u dev -- ...`.
- `ENV` values reach the session as-is: the entrypoint switches to `dev` with `setpriv`, which keeps
  the environment, so there is no allow-list to maintain.
- Never `COPY` `.claude-history` (Claude's OAuth tokens): `sandbox.sh` creates a `.dockerignore`
  excluding it if the directory has none, and warns if an existing one doesn't.

## sandbox.conf

Plain bash, sourced on the host before every launch; an environment variable of the same name
overrides it (`SANDBOX_PORTS= ai-sandbox/sandbox.sh` publishes nothing, once). A `SANDBOX_*` name the
file sets that is not listed here gets a warning, since it would otherwise silently do nothing.

Write only what the project needs in it: a setting that isn't there has the default below, which a later release can improve.

| Setting                       | Default          | Meaning                                                                                                                           |
| ----------------------------- | ---------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `SANDBOX_PORTS`               | *(empty)*        | `host:container` pairs to publish, on the host's loopback unless an entry names its address (`0.0.0.0:host:container`)            |
| `SANDBOX_CACHE_VOLUMES`       | *(empty)*        | `name:/container/path` pairs, each a named volume `<sandbox-name>-<name>` that survives teardown                                  |
| `SANDBOX_NPM_DIRS`            | *(empty)*        | dirs (relative to the project, `.` = root) to `npm ci` on open, when the lockfile changed; one with no `package.json` warns       |
| `SANDBOX_ENV`                 | *(empty)*        | extra `KEY=VALUE` environment; a bash array for a value with spaces: `("KEY=a b")`                                                |
| `SANDBOX_LAYERS`              | *(empty)*        | shared layers to build the project's Dockerfile on: `android`, `playwright` (see *Optional layers*)                               |
| `SANDBOX_BUILD_ARGS`          | *(empty)*        | `KEY=VALUE` build args for the project's Dockerfile, in the same two forms: how it learns anything from outside its build context |
| `SANDBOX_RUN_ARGS`            | *(empty)*        | extra `docker run` flags, passed through as-is                                                                                    |
| `SANDBOX_HISTORY_DAYS`        | `14`             | days of Claude session history (transcripts, file history, tool results) to keep; older is deleted at startup                     |
| `SANDBOX_REMOTE_CONTROL`      | `true`           | whether Claude starts its Remote Control bridge with each session                                                                 |
| `SANDBOX_PASTE_CHANNEL`       | `true`           | whether the running Claude session gets each `paste-image` image by itself                                                        |
| `SANDBOX_STEADY_TERMINAL`     | `true`           | whether Claude's output waits while IntelliJ's terminal is resized or under 10 rows high (see *Repeated messages*)                |
| `SANDBOX_QUIET_COMMANDS`      | `true`           | whether each command Claude runs is one line in the conversation (see *Quiet commands*)                                           |
| `SANDBOX_IDE_CONTEXT`         | `true`           | whether Claude sees the open file and selected lines in the host's IDE (this project's files only)                                |
| `SANDBOX_BROWSER_LOGIN`       | `true`           | whether Claude's `/login` opens the host's browser and gets the sign-in back by itself, with no code to paste                     |
| `SANDBOX_DEVICES`             | *(empty)*        | host devices to pass in (`/dev/kvm`); one the host lacks is skipped with a warning                                                |
| `SANDBOX_PIDS_LIMIT`          | `32768`          | most processes (threads included) the sandbox may run, nested containers too; `unlimited` turns it off                            |
| `SANDBOX_BLOCK_LOCAL_NETWORK` | `true`           | refuse connections to the host's LAN, the host and link-local addresses                                                           |
| `SANDBOX_LOCAL_NETWORK_ALLOW` | *(empty)*        | IP addresses or CIDRs to let through the block                                                                                    |
| `SANDBOX_SUDO`                | `false`          | give `dev` passwordless sudo                                                                                                      |
| `SANDBOX_PROTECTED_PATHS`     | the default list | paths (relative to the project) the host runs, mounted read-only; replaces the default list, `""` protects nothing                |
| `SANDBOX_NAME`                | derived          | pin the docker name prefix instead of deriving it from the checkout's path                                                        |
| `SANDBOX_TZ`                  | host's zone      | the sandbox's timezone (IANA name)                                                                                                |

Two more are read from the environment only: `PROJECT_DIR` (default: the submodule's parent) and
`SANDBOX_CONFIG_DIR` (default: `$PROJECT_DIR/ai-sandbox-configuration`).

## Start-up and per-open setup

At every start, as root, [`entrypoint.sh`](image/final/entrypoint.sh) starts the nested `dockerd`,
applies the host's timezone, hands the mount points to `dev`, and runs the optional layers' start-up hooks and then the project's
`entrypoint.d/*.sh` (in name order; a failure is reported, not fatal). Then, as `dev`,
[`launch.sh`](image/final/launch.sh) recovers Claude's login from its own snapshot if an abrupt
teardown lost it, and re-asserts the sandbox's Claude settings (`SANDBOX_REMOTE_CONTROL`, permissions
bypassed, and the `SANDBOX_HISTORY_DAYS` transcript cleanup).

Every open **from a terminal** then runs [`setup.sh`](image/final/setup.sh), whose steps are guarded so
a re-open is a fast no-op. That includes `run <cmd>` in a terminal: only a launch with no TTY on stdin
(a script, a pipe) skips it.

1. `git submodule update --init`, if the project has an uninitialised submodule.
2. `npm ci` (`npm install` where there is no lockfile) in each `SANDBOX_NPM_DIRS` dir, when its lockfile
   changed. `ci` because `install` trusts the hidden `node_modules/.package-lock.json`, so it can report
   "up to date" over packages that do not match it.
3. Playwright's Chromium, for each of those dirs that declares Playwright, when its version changed. Only
   the browser: its OS libraries come from the `playwright` layer (see [Optional layers](#optional-layers)), and it
   belongs in a `pw:/home/dev/.cache/ms-playwright` cache volume.
4. Claude's background jobs (`~/.claude/jobs/<id>`) unchanged for `SANDBOX_HISTORY_DAYS`, which the
   transcript cleanup does not cover (a job's `tmp/` can hold gigabytes). Pinned jobs are kept.
5. The PreToolUse guards, which fail silently, so they are proven here, in the environment that will run
   them, before any work happens: the organisation's ([`rules/hooks/`](rules/hooks), also checked for
   being registered in `.claude/settings.json`), then the project's
   `.claude/hooks/tests/run-hook-tests.sh`, if it has one.
6. The project's `setup.d/*.sh`, in name order, with `step`/`skip`/`warn`/`none` and `STATE_DIR` (for
   "already done" markers, persisted with `~/.claude`) available.

## Shutdown — how the container is torn down

`sandbox.sh` stops **and removes** the container whenever the launcher ends:

- **closing the terminal tab or quitting IntelliJ** — SIGHUP/SIGTERM fires the launcher's trap. *This
  is the everyday "stop" in terminal mode*, where IntelliJ shows no ■ Stop button.
- the **`Claude Sandbox (Stop)`** run configuration, or `ai-sandbox/sandbox.sh stop`.
- `exit` / Ctrl-D in the session.
- **starting the same project's sandbox again** (see *Independence*).

The trap runs `docker stop -t 10` (the grace lets Claude finish its atomic rewrite of `.claude.json`),
and `docker run` is launched as `… & wait` so the trap fires the instant the signal arrives rather
than after IntelliJ has escalated to SIGKILL. `--rm` then removes the container, and the nested
`dockerd` plus everything it spun up dies with it.

## Persistence

`<name>` is the derived sandbox name (`docker ps` shows it).

| Mount                                       | Kind             | Holds                                                                           |
| ------------------------------------------- | ---------------- | ------------------------------------------------------------------------------- |
| `ai-sandbox-configuration/.claude-history/` | bind-mounted dir | Claude auth, session transcripts, memory, onboarding state; the shell history   |
| `<name>-skills`                             | named volume     | Claude's skills (`~/.claude/skills`): your own, and those synced from claude.ai |
| `<name>-docker`                             | named volume     | the nested Docker's images/layers/build cache                                   |
| `<name>-<cache>`                            | named volume     | each `SANDBOX_CACHE_VOLUMES` entry (`~/.m2`, `~/.gradle`, ...)                  |

`.claude-history/` is a plain directory in the checkout (with a `*` `.gitignore` of its own, so no
project `.gitignore` needs to know about it): inspect it with `ls`, back it up with `cp -r`, wipe it
with `rm -rf`. The rest, apart from the skills, are pure rebuildable caches, so they stay named volumes.

**Skills are in a volume, not in `.claude-history/`.** Claude syncs skills by renaming directories, which
crashes IntelliJ's file watcher when they are in the project (`table error: collision` in `idea.log`, then
"cannot receive filesystem event notifications"). The first launch with the volume copies in what
`.claude-history/skills/` held; after that the sandbox no longer uses that directory, so a skill added to it
on the host is not seen. A skill for the project belongs in its `.claude/skills/`. For a personal one, with the
sandbox running (`<name>` is the container's name too):

```bash
docker cp my-skill <name>:/home/dev/.claude/skills/                # add one from the host
docker exec -u root <name> chown -R dev:dev /home/dev/.claude/skills/my-skill
docker cp <name>:/home/dev/.claude/skills ./skills-backup           # back them all up
```

With the sandbox stopped, `docker volume rm <name>-skills` wipes them (the next launch copies
`.claude-history/skills/` in again, if it holds any). Like the other volumes it is named after the checkout's
path, so personal skills do not follow a checkout that is moved: back them up first.

**The open file and selection in your IDE** reach Claude as they do outside the sandbox (`⧉ 2 lines selected`,
`⧉ In code.txt`, and the plugin's *Send to Claude* shortcut), when an IDE with the Claude Code plugin has the
project open at launch. It goes one way: [`host/ide-relay.py`](host/ide-relay.py) listens to the plugin on the
host and writes the latest selection to a directory the sandbox mounts read-only, and
[`image/final/ide-bridge.mjs`](image/final/ide-bridge.mjs) stands in for the IDE inside. The sandbox gets neither
the plugin's token nor a route to it, so there are no IDE diffs or diagnostics in there, and only files inside
the project are passed on. A selection made before Claude connected is not seen until it changes (the plugin
doesn't resend it). It needs `python3` on the host, and is not available on Windows. `SANDBOX_IDE_CONTEXT=false`
turns it off.

**Signing in** (`/login`) works as it does outside the sandbox: Claude opens your browser on the host, and the
sign-in comes back to the sandbox by itself, with no code to paste. The sandbox's `BROWSER`
([`image/final/open-browser.sh`](image/final/open-browser.sh)) hands the sign-in URL to
[`host/login-relay.py`](host/login-relay.py), which opens it only if it is Claude Code's own sign-in, listens on
the port Claude's callback names on the host's loopback, and passes the browser's return into the container. Any
other URL is refused, and then (or when the port is taken on the host) Claude falls back to its link and the
pasted code. It needs `python3` on the host, and is not available on Windows. `SANDBOX_BROWSER_LOGIN=false` turns
it off.

**Copying text from Claude.** The sandbox has no clipboard, so Claude's copy on select asks the terminal to
copy instead (OSC 52), which IntelliJ's ignores. The sandbox turns it off there, unless you have set it
yourself: highlight the text, then copy it with IntelliJ (Ctrl+C or right click). *Copy on select* in
Claude's `/config` turns it back on, for a terminal that supports it.

**Shell history** (`shell`, `attach`, and any interactive bash in the sandbox) is kept in
`.claude-history/.sandbox-state/bash_history` and written after every command, so it survives a
closed tab, a re-attach and a new container alike.

**Host paths work in the sandbox.** On a Linux or macOS host the project is mounted a second time at
its host path (the same directory), and Claude runs there. So a file dragged from IntelliJ into the
terminal, a path from *Copy Absolute Path* or a host build's stack trace opens in the sandbox, and the
file paths Claude prints are links IntelliJ can open. `/work` is still mounted, for scripts and older
transcripts. Claude keys its sessions by the directory it runs in, so each launch links that key to
`.claude-history/projects/-work`, where the sessions of earlier launches are (and still the one real
directory: a moved checkout, or an older ai-sandbox in `/work`, finds them all), and copies the
project's `/work` settings in `.claude.json` (backed up first, to
`.sandbox-state/claude.json.before-host-path`). The up-arrow prompt history of earlier launches stays
with `/work`. On Windows, Claude runs in `/work` as before.

**Claude's temporary directory** (its session scratchpads: the screenshots and other files it shows you)
is `.claude-history/.sandbox-state/tmp`, not the container's `/tmp`, so those files are on the host.
On a Linux or macOS host it is mounted inside the container at its **host** path. The
`[image] <path>` lines Claude prints then name a file the host can open: in IntelliJ's terminal (whose
`TERMINAL_EMULATOR`, like `TERM_PROGRAM` and `COLORTERM`, is passed into the sandbox so Claude knows
the terminal) the path is a link that opens the picture in the IDE. On Windows it is mounted at
`/opt/ai-sandbox/tmp` instead, which the host cannot open, but the files are still in that directory.
Files older than `SANDBOX_HISTORY_DAYS` are deleted at the next launch.

**The `-docker` volume is the one that grows.** Every nested build leaves layers and BuildKit cache
behind; measured at 77 GB on a two-month-old sandbox of a build-heavy project. The image bakes in a
BuildKit GC policy ([`daemon.json`](image/base/daemon.json): 20 GB cap, a week's retention), and
each start removes images that a rebuild replaced, and those built or pulled over 14 days ago that no container has
([`prune-images.sh`](image/final/prune-images.sh)). Containers and volumes are never removed by themselves.
`sandbox.sh prune` does all of it at once, with stopped containers and unnamed volumes too — inside the running sandbox if there is one, so the
session is untouched. Remove a sandbox's volumes entirely with `docker volume rm <name>-docker ...`.

The host's own Docker keeps every rebuild's layers too; with multi-GB project images, cap its build
cache in the host's `/etc/docker/daemon.json` (then restart Docker):

```json
"builder": { "gc": { "enabled": true, "policy": [ { "maxUsedSpace": "100GB" } ] } }
```

## Updating versions

`ai-sandbox/sandbox.sh update-versions` bumps every `FROM image:tag` and `# syntax=` line (within its major) and every
pinned package in a `BEGIN/END DEBIAN PACKAGES` block, in this repo's base Dockerfile **and** the
project's. Then launch to prove the new pins install. The base's pins are this repo's to commit; a
project's are the project's, so a project consuming this repo as a submodule uses `--project-only`.
A project whose own update script manages its image tags (a JDK proven before it is pinned, a Maven kept
in step with `pom.xml`) adds `--packages-only` and calls it for the Debian packages alone, which resolve
against the base's Debian release - so there is no need to re-implement that mapping per project.

Debian removes a package's old version when it releases a new one (Chromium's often), and then a sandbox that pins it can't be built. If that
stops a launch, the launcher updates the packages in the project's `BEGIN/END DEBIAN PACKAGES` blocks by itself, builds again, and asks
Claude to review the change and to look for the same versions elsewhere in the project. A new conversation starts with that review; a
continued or resumed one shows a message, and Claude knows about it from your next prompt on. The change is yours to commit. Nothing is
updated by `sandbox.sh build`, or when the build fails for another reason.

The pins must keep moving, because Debian removes a superseded package version from its repositories and
a dead pin fails the build on any host that does not already have the image.
[`.github/scripts/update_dependency_versions.sh`](.github/scripts/update_dependency_versions.sh) bumps
everything this repo pins - the base, the optional layers, both examples, the GitHub Actions and the
`code-quality-config` submodule (see [Linting](#linting)) - so run it whenever a clean build fails on a
missing package version, then `./sandbox.sh build`. The
[`monthly_version_update.yml`](.github/workflows/monthly_version_update.yml) workflow runs it on the 1st
of each month (leaving out the `android-gradle` example, too large to prove on a hosted runner; of the `android` layer it
proves the SDK installer and ImageMagick), proves the result
builds and still lints, and pushes it to `master`, which releases it.

> If configuration ever moves from Dockerfiles to declarative package lists (apt/pip files), the
> version tooling — this script and the projects' own — needs a new solution: it depends on the
> Dockerfile shape above.

## Upgrading a project

```bash
ai-sandbox/sandbox.sh update          # or: update 1.2.3
```

This is the one command for taking a project to a new release. It moves the submodule to the newest
`X.Y.Z` release tag (or the one given) - which brings every change to the launcher, the image and the
organisation rules - and then, run by **that** release, adds what the release brings to the project:

- **new run configurations** in `.run/` (one you deleted comes back, as it is part of the set);
- **new settings** the release needs: the organisation rules import in `CLAUDE.md`, and
  `.claude/settings.json`'s `"attribution": false` and hook guards.

It never overwrites or deletes a file: what is already there is the project's. The configuration
directory is not re-scaffolded either (a `Dockerfile` you removed stays removed). A release that needs an
existing file changed does it as a step of its own in `update`, and says so. Running `update` again does
no harm. It refuses if the submodule has local changes, and it doesn't commit: review and commit the moved
submodule along with any files it added or changed. The next launch rebuilds the image.

`init` is not part of upgrading: it is for a new project only, and on a project that is set up already
(it has `ai-sandbox-configuration/sandbox.conf`) it fails with an error that suggests `update`. Upgrading
from 1.2.2 or older shows that error too, because that release's `update` ends by running the new
release's `init`. The submodule has moved by then, so run `update` once more to add what the release
brings.

A project's own update script can still move the tag itself. If it does, run `ai-sandbox/sandbox.sh update`
afterwards with that tag (`update X.Y.Z`): with the submodule already there, it only adds what the release
brings. `update` only exists from 1.1.0, so a project on 1.0.x moves by hand once, and lets that release's
`init` add the rest: `git -C ai-sandbox fetch --tags && git -C ai-sandbox checkout <tag> && ai-sandbox/sandbox.sh init`.

## Developing ai-sandbox in its own sandbox

This repo is its own sandbox project. It runs its **working tree**, not a published tag: making the repo
a submodule of itself would nest one copy per release under any consumer that clones `--recursive`.
`sandbox.sh` spots this case (an `ai-sandbox-configuration/` of its own, and no superproject) and uses
the repo itself as the project. Its configuration (a `Dockerfile` that adds `shellcheck`), its run
configurations (launching `$PROJECT_DIR$/sandbox.sh`) and its `.claude/` files are committed, so `init`
isn't needed here and refuses to run. The run configurations are in `.idea/runConfigurations/`, not
`.run/`: IntelliJ loads every `*.run.xml` in a project, a submodule's included, so a consuming project
would get them too, and they would shadow its own configurations of the same name with a script path
that doesn't exist there. Edits to `image/` or `sandbox.sh` take effect at the next launch:
if one breaks the sandbox, fix it from the host.

## Linting

[`.github/scripts/lint_and_tests.sh`](.github/scripts/lint_and_tests.sh) lints the workflows, shell scripts, Dockerfiles and
Markdown, and tests the organisation's guards. It is the gate that every project shares, from the
[`code-quality-config`](https://github.com/zodac/code-quality-config) submodule, which also has the linters' rules and versions: after
cloning, run `git submodule update --init`. What is particular to this repo is in
[`code-quality-config-overrides`](code-quality-config-overrides/README.md). The submodule is for this repo's own linting only - a
project consuming ai-sandbox has its own, and doesn't get this one unless it clones `--recursive`.

The release workflow runs the gate before it tags anything, so a documentation-only push (which isn't
released) is not linted in CI: run `.github/scripts/lint_and_tests.sh markdown` before pushing one.

## Releases

Every push to `master` that changes more than documentation (Markdown files and `.claude/`) is released
by [`.github/workflows/publish.yml`](.github/workflows/publish.yml): it is tagged with the version in
[`VERSION`](VERSION), gets a GitHub release with the text of [`RELEASE_NOTES.md`](RELEASE_NOTES.md) and a
changelog grouped by commit `[Category]`, and `VERSION` is bumped to the next patch. Write what a project
must know or change in `RELEASE_NOTES.md`; each release empties it. For a minor or major release, edit
`VERSION` before pushing. Projects pin a **tag** of this repo as their submodule, and move to the newest
one with their own update scripts. The base and the `java-maven` example are built and the tree is
[linted](#linting) first, and a failure stops the release; `android-gradle` is too large to build on a
hosted runner.

## Notes

- **The host's git settings are copied in on every launch**, so identity, aliases and preferences need
  no configuring in the sandbox: `git config --global --includes` and the global ignore file, as of that
  launch, with a repository's own `.git/config` still taking precedence. Left out are credentials and
  URL rewrites, anything matching token/password/secret, commit signing, LFS and other host programs,
  and host paths ([`export_git_config`](sandbox.sh) has the list). Aliases are copied as they are, so
  keep secrets out of them. A `git config --global` in a session lasts until the container goes. The base
  image has `vim` (and so `vi`); a host `core.editor` naming anything else needs adding to the project's
  Dockerfile.
- **This is settings, not access: a sandbox can commit but not push.** The image has no SSH client and
  no credentials, so pushing or fetching a private remote needs a `gh auth login` and an HTTPS remote.
- **`gh` ships no credentials, and nothing persists any.** A `gh auth login` is entered per session and
  dies with the container. That is deliberate: adding a token passthrough or a volume for
  `~/.config/gh` is a policy decision that has already been taken the other way.
- **Windows (Git Bash)** works the same: point the run configurations' interpreter at Git Bash
  (`C:\PROGRA~1\Git\bin\bash.exe`, the 8.3 path avoiding IntelliJ's space-escaping bug); `sandbox.sh`
  converts paths for Docker Desktop itself.

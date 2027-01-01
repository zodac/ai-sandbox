# Design decisions (agreed)

The full reasoning, tests and rejected alternatives behind the short list in `.claude/CLAUDE.md` (*Design decisions*). It is read on
demand, not imported, to keep every session's context small. A changed decision is updated here, and there too if its short rule changes.

- **Layered image**: `ai-sandbox-base:<content-hash>` (shared by all projects) → the project's
  Dockerfile (optional) → a thin final layer with Claude Code + the sandbox scripts. Claude Code is on
  top so its near-daily releases never invalidate a project's (possibly 10 GB) toolchain layers.
  Downloads belong in their own build stages, COPY'd in, so a base rebuild only re-copies them.
- **Optional layers** (`image/layers/<name>/`, `SANDBOX_LAYERS`; agreed with the user, 2026-12-31): what several projects need but not all.
  DiceFive's and LudoPlus's Dockerfiles were 365 identical lines. Rejected: one file per project type to copy (the example had already
  drifted from them), and putting it in the base (10 GB for everyone).
    - A layer declares a version it needs from the project as an `ARG` with no value. `resolve_layers` takes it from `SANDBOX_BUILD_ARGS`,
      or from the same `ARG` in the project's Dockerfile: `EMULATOR_API` was already read there by the projects' CI and
      code-quality-config's updater, so a file of its own would have been a second place.
    - The tag is a hash of the image below, the layer's directory and those versions, so the layers are shared, and sorted by name so that
      their order in the setting doesn't matter. `android` comes first: a new Playwright then never rebuilds it.
    - The JDK stays the project's (it follows the Gradle toolchain); the layer borrows one only to create the virtual device.
    - The emulator's own libraries are installed by the `android` layer. They used to come with Playwright's by accident. Unpinned, as a
      removed version would stop every Android sandbox until ai-sandbox's next release.
    - Start-up hooks of a layer go in `/usr/local/share/ai-sandbox/entrypoint.d/`, and run before the project's.
- **Base stays minimal**: only what every sandbox needs (Debian, nested Docker, Node for Claude, git,
  gh, jq, python3, ...). Toolchains (JDK, Maven, Gradle, Android, ImageMagick, fonttools, ...) and
  **Playwright** belong to each project's own Dockerfile - Playwright is NOT in the base.
- **Version pins**: every Dockerfile keeps pinned versions with `# BEGIN DEBIAN PACKAGES` /
  `# END DEBIAN PACKAGES` blocks, because the update-versions scripts (here and in most of the
  user's repos) depend on that shape. Configuration is Dockerfile-based for now; if we ever move to
  declarative package lists (apt/pip files), flag that the version-update tooling needs a new
  solution.
- **No build-check suppressions**: a Docker build warning is fixed, not skipped (the user's call, 2026-12-31). So `BASE_IMAGE` and
  `PROJECT_IMAGE` have a default (`ai-sandbox-base:unset`) that never exists and is never used, which `update` adds to an existing
  project's Dockerfile (`ensure_base_image_default`), and the final image's `ARG LANG` has none, as a default there would replace the
  `LANG` of the project's image.
- **A dead Debian pin is updated at launch** (`rebuild_with_new_packages` in `sandbox.sh`; the user asked, 2026-12-31, as Chromium's pin
  broke launches often). Only on a launch, never in `sandbox.sh build`, which the monthly updates run to prove their pins; only for "Version
  ... was not found", found by building again with plain output (the first build keeps Docker's live progress, so its output isn't captured);
  and only the packages, not the images. The base's pins are not touched: they are in a submodule at a release, so the launcher suggests
  `update`. The review note is `.claude-history/.sandbox-state/launch-notice.txt`. `session.sh` makes it the first prompt of a new
  conversation; a continued or resumed one gets it from a SessionStart hook in `managed-settings.json`, as context only: `--resume <text>`
  searches for a session, a hook's `initialUserMessage` works only without a terminal, and a turn in a long, uncached conversation is costly.
- **Independence**: every docker name (container, image, hostname, cache volumes) is derived from the
  project directory's basename **plus a short hash of its absolute path**, so separate checkouts and
  separate IntelliJ instances never share state. Relaunching the *same* project replaces its running
  sandbox (they would share `~/.claude`); `attach` opens a second shell into the running one,
  and `sandbox.sh claude` (`join`) a second Claude session.
- **Parallel sessions share ONE container**, not one each: a second container on the same checkout would
  isolate nothing (same files and git index), and two nested dockerds can't share the `-docker` volume. Work
  that needs isolating needs a second clone. `launch.sh` holds what is done once per container;
  `session.sh` what every session needs (renderer, paste channel, steady terminal), and `join` runs only
  the latter. Anything added there must be safe beside a live Claude. `supervisor.py` is PID 1: the container
  stays up until its last Claude session ends (the first tab then waits), and a `docker stop` (first tab
  closed, Stop) sends SIGTERM to every session, not just the first. The first tab can't close alone: its
  launcher owns the relays and the teardown checks. Killing a `docker exec` client leaves its process running, so `join`'s trap ends it by pid.
- **Resume must keep working**: `run claude --dangerously-skip-permissions --continue|--resume`
  (verbatim, as existing run configs use), plus `continue` / `resume` shorthands.
- **IntelliJ run configs** are generated into the project's `.run/` (committed). They must contain no
  host file paths or personal information - only `$PROJECT_DIR$`-relative paths.
- Only the project directory (and the config dir) is mounted; never `$HOME` or the host Docker socket.
- **Not `--privileged`** (from 1.3.0): the nested daemon gets `CAP_SYS_ADMIN` + `CAP_NET_ADMIN` (+
  `CAP_SYS_PTRACE` from 1.4.0: without it, every nested container with a non-root user failed with
  `bind-mount /proc/<pid>/ns/net ...: permission denied` - the linters' images among them), seccomp and
  AppArmor off and `--cgroupns private`; `entrypoint.sh` (`open_up_for_dockerd`) makes the cgroup tree
  writable (moving everything to an `init` child so the controllers can be delegated) and only
  `/proc/sys/net` - never all of `/proc/sys` (`systempaths=unconfined` would expose
  `kernel.core_pattern`, a host escape). Host devices come in only through `SANDBOX_DEVICES` (`update`
  adds `/dev/kvm` to a configuration that uses it: `ensure_devices_setting`); `SANDBOX_PRIVILEGED`,
  the escape hatch, was removed in 2.0.0, as no project ever set it. Also on by default: the local-network block (an nft table in `entrypoint.sh`,
  `SANDBOX_BLOCK_LOCAL_NETWORK` / `SANDBOX_LOCAL_NETWORK_ALLOW`; DNS to resolv.conf's servers stays open,
  as this host's is the LAN router), loopback-only ports, `--pids-limit 32768`, the base's FROMs pinned
  by digest (the update script refreshes a digest only where one is pinned) and Docker's APT key checked
  against its fingerprint. The block FAILS CLOSED: the entrypoint refuses to start if nft fails or its
  self-test (a probe of the gateway and 169.254.169.254, checked by the rules' `rejected` counter) shows
  nothing refused. **`dev` has no sudo** (`SANDBOX_SUDO=true` restores it; the entrypoint writes the rule
  at start): the entrypoint opens `SANDBOX_DEVICES` to `dev` through a `sandbox-devices` group, and
  `prune` runs as root through `SANDBOX_ROOT_COMMAND`. **The files the host runs are read-only** in the
  sandbox (`SANDBOX_PROTECTED_PATHS`: the submodule, sandbox.conf, .git/hooks, .claude
  settings/hooks, .idea, .run, .vscode, .envrc), and creating a missing one is reported at teardown
  (`report_created_host_files`); this repo's own sandbox.conf lists a smaller set, as work here edits
  sandbox.sh, settings.json and .idea/runConfigurations. **.git/config stays writable** (the user's call:
  read-only broke `git submodule init`, `git branch -u`, `git config --local`); the keys in it (and each
  submodule's) that make git run a program are recorded at launch and any added/changed one is reported at
  teardown (`report_risky_git_config`, `RISKY_GIT_KEYS`). Claude is told all this by a managed-policy
  `/etc/claude-code/CLAUDE.md` the entrypoint writes at start (`write_claude_note`), and a `sudo` in a
  session is a script in /usr/local/bin saying what to do instead. All of it guards against accidents, not
  hostile code: the nested daemon's `docker` group is still root, and SYS_ADMIN without a user
  namespace has ways out. A real boundary needs sysbox or a rootless
  nested daemon without sudo. **Remote Control stays on by default: the user relies on it.**

- **Containers are `--rm`, deliberately** (the user asked; keep it). A kept container would be frozen at
  its creation: the old image after a rebuild, and the old mounts/ports/env from before a `sandbox.conf`
  edit. Restarting one saves almost nothing (the entrypoint and nested dockerd run again either way; a
  no-op relaunch is ~4s). Everything worth keeping is in volumes or `.claude-history`. A launch skips
  `docker build` when none of its inputs changed (`build_key`, a label on the final image; from 1.3.0) -
  `sandbox.sh build` always builds. A launch from a terminal asks before replacing a running sandbox
  (`confirm_replace`; `SANDBOX_REPLACE=true` or no terminal skips it), and an unknown command word is
  refused instead of launched (from 1.3.0).
- **Run configs stay in the project's root `.run/`**, generated by `init` and synced by `update` (the
  "Claude Sandbox" name prefix is ai-sandbox's: the project's own edits to those are overwritten) - not
  shipped inside the submodule. The interactive ones, and Paste Image (from 1.3.0, beside the running
  sandbox), run in the Terminal tool window (`EXECUTE_IN_TERMINAL`); Stop runs in the Run window.
  Committed files would hardcode the submodule's directory name. The templates are named
  `*.run.xml.template` on purpose: IntelliJ loads any `*.run.xml` in a consuming project, and the
  unsubstituted templates (`@SANDBOX_DIR@/sandbox.sh`) then shadowed the generated configs of the same
  name, failing with "Shell script not found". The same goes for this repo's own configurations: from
  1.1.0 to 1.2.1 they were in `.run/`, and every consumer's IntelliJ loaded them from the submodule, where
  `$PROJECT_DIR$/sandbox.sh` doesn't exist ("Shell script not found" again). They are in
  `.idea/runConfigurations/` now (the one `.idea/` path `.gitignore` lets through), which IntelliJ reads
  only from the project's own root; Publish's lint job fails on any committed `*.run.xml`.
- **`~/.claude/skills` is a named volume** (`<name>-skills`, `SKILLS_VOLUME`), the rest of `~/.claude` stays in
  the checkout. Claude's skill sync renames directories (into `synced/<id>/.staging/` and `skills/.trash`),
  and IntelliJ's `fsnotifier` exits on a renamed directory it watches ("table error: collision"), then is
  disabled until the IDE restarts. All 43 `.claude-history` collisions in the user's `idea.log` (to 2026-12-23)
  were in `skills/`; the user chose this over moving the whole history to `~/.local/share` (which gives up "it
  travels with the checkout" and mounts from `$HOME`). Any other directory rename in the project can still
  trigger it (Diurnal's `node_modules` did). `entrypoint.sh`'s `import_skills` copies the old directory in once.
- **Shell history** (interactive bash only) lives in `.claude-history/.sandbox-state/bash_history`,
  appended per command (`image/final/bashrc.sh`), because a closed IntelliJ tab kills `docker exec`
  without bash ever saving.
- **Git settings** are a sanitised copy of the host's global config (`export_git_config` in `sandbox.sh`,
  installed by `launch.sh` via `.sandbox-state`), not a mount of `~/.gitconfig`. Credentials stay out: the
  sandbox can commit but not push (no SSH client, per-session `gh auth login`).
- **The project is also mounted at its host path, and Claude runs there** (`mirrored_path`,
  `SANDBOX_WORKDIR`; not on Windows, where it stays `/work`), so host paths (drag and drop, Copy Path)
  work inside, and the file paths Claude prints - links, with `TERMINAL_EMULATOR` passed in - open on
  the host (`file:///work/...` opened nothing). `/work` stays mounted. Claude keys three things by its
  cwd, resolved through symlinks: `projects/<key>`, `.claude.json`'s `projects` map and
  `history.jsonl`'s `project`. `launch.sh`'s `link_project_state` keeps that non-destructive:
  `projects/<host key>` is a symlink to `projects/-work` (still the one real dir, so moved checkouts and
  older tags find everything), the `/work` entry in `.claude.json` is copied once (backup:
  `.sandbox-state/claude.json.before-host-path`), and `history.jsonl` is left alone (old up-arrow
  prompts are not offered). Whether Claude follows the symlinked project dir is checked only by the
  user, in a logged-in sandbox.
- **No clipboard in the sandbox, by design**: mounting the X11 socket gives keylogging/screen capture,
  and Wayland (data-control) lets it read every copy without focus. `sandbox.sh paste-image` (and the
  `Paste Image` run config) runs on the HOST, on demand: it saves the clipboard's PNG into
  `.sandbox-state/tmp/pastes/` and puts its in-sandbox path on the clipboard (Ctrl+V still works). The
  running session gets the image by itself through a Claude Code **channel**: `image/final/paste-channel.mjs`,
  an MCP server with the experimental `claude/channel` capability, polls `pastes/` and pushes each new image
  as a prompt (one short turn per paste: it asks Claude for a one-line acknowledgement, not to read the
  image yet; every session gets each image). It is an **approved channel plugin**,
  `sandbox-paste@ai-sandbox`, from a plugin marketplace in the image (`image/final/claude-plugins/`), approved
  by `/etc/claude-code/managed-settings.json` (`channelsEnabled`, `allowedChannelPlugins`); `session.sh`
  installs it once into the config dir and adds `--channels plugin:sandbox-paste@ai-sandbox` to an
  interactive `claude` (not to a subcommand, `-p`, or a `claude` typed in a shell).
  `SANDBOX_PASTE_CHANNEL=false` turns it off. Why a plugin: a plain server needs
  `--dangerously-load-development-channels`, whose confirmation dialog shows at every start, with no setting
  to skip it. Managed settings are read ONLY from `/etc/claude-code` (this build compiles out the path
  override), so the approval cannot be tested from inside a sandbox, where `dev` has no root.
  It answers with protocol `2025-06-18`: Claude drops channel messages on the newest ("modern") revision.
  Rejected: a per-message UserPromptSubmit hook (runs on every message for a rare feature) and tmux
  send-keys (tmux takes over scrollback and the mouse in IntelliJ's terminal).
  Tested on X11 only; the Wayland, macOS and Windows branches are untested.
- **Claude's copy on select is off in IntelliJ's terminal** (`launch.sh`: `copyOnSelect` in `.claude.json`,
  only while unset). With no clipboard program Claude copies by OSC 52, which IntelliJ ignores, and shows a
  notice on every highlight that no setting hides. IntelliJ's own Ctrl+C / right click do copy.
- **Claude uses the classic renderer in IntelliJ's terminal** (`session.sh` exports
  `CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN=1`, unless settings.json has a `tui` key, which `/tui` writes). The
  fullscreen renderer (on by default through the `tengu_pewter_brook` feature flag) paints every cell, so a
  selection there took in all the padding and copies came out full of trailing spaces.
- **Claude runs behind a PTY relay in IntelliJ's terminal** (`image/final/steady-terminal.py`, added by
  `session.sh` to an interactive `claude`; `SANDBOX_STEADY_TERMINAL=false` turns it off). Every resize makes
  Claude reprint the end of the conversation under the copy that has scrolled off, and a tool window
  collapsed to 2-6 rows mid-stream filled the scrollback with repeated messages and empty input boxes (25
  duplicates in one collapse and reopen; 0 behind the relay). Fullscreen duplicates on a resize too. The
  relay holds the output while the size is changing (0.3s) or under 10 rows (until it grows, or a key is
  pressed). Since 2.0.3 it also keeps its own copy of all that Claude has drawn: the screen (`Screen`) and the last
  5,000 lines that have left it (`Display.log`). In step, output passes through unchanged. After a resize it erases the real terminal WITH its
  scrollback, and writes all of it again from the copy (about 30 ms in JediTerm). Why: JediTerm pushes the top lines into the scrollback when
  it shrinks, and adds blank rows when it grows, where Claude expects the lines back. And a resize reaches the relay late (IntelliJ, Docker,
  SIGWINCH), so what is written meanwhile lands on the wrong rows. The price: what was in the scrollback before Claude started is gone after
  the first resize, and the view jumps to the end. It is erased 0.1s before it is written: a view that is scrolled up by even one line is moved
  up by each line written, so to the top, unless IntelliJ has seen an empty scrollback first. While the size changes, only the visible rows are
  drawn, from the copy.
  A panel that gets a row less and that row back at once moves its lines without any other size arriving here, which lost one line from the
  middle. So the terminal is asked for its cursor (`ESC[6n`) before each update, and another row than expected counts as a resize. Asking
  less often misses it: Claude's next line puts the cursor right again. After 3 wrong answers in a row it stops asking.
  Given fewer rows, Claude redraws only what fits and never prints the lines in between. So it gets a smaller height only after 1s of
  silence, and never under 7 rows, where its output always waits, key or not. A redraw is joined to the log where their text is the same (by
  letters alone for another width, which can start halfway an old line); if nothing matches, both are kept. `ESC[3J` (`/clear`) empties the log.
  Claude redraws the whole screen in two ways, which differ per session for no known reason: from `ESC[H`, or by moving up to the first row,
  clearing the rows one by one and moving up again. The relay must know both (`redraw_start`): one it doesn't know is taken for new text, which
  repeats and loses lines. The simulated Claude only ever used the first, so tests must also turn it into the second. A redraw can
  have more lines than the screen has rows. Until Claude has redrawn for a size it gets no other one (at most 1s, 2s for another width).
  Rejected, after building each: leaving out lines by count (lost lines), and working out what the terminal had done to its rows, by asking
  for its cursor and painting only the difference (still repeated lines, and left old input boxes when the panel closed).
  40 hostile sequences (3-10 resizes and keys in a few seconds, 120 ms delay): the relay before lost 37 lines and repeated 717, this one none.
  Test with a delay: without one, nearly every version looked right. It undoes a Ctrl+Z
  (no shell is there to `fg`). Reproduced headless: Claude against a mock streaming API, its PTY read by
  IntelliJ's own `JediTerminal` (`lib/intellij.libraries.jediterm.core.jar`), counting unique markers. JediTerm has to run live, as it is
  resized before the relay knows: `org.jetbrains.jediterm:jediterm-core` from `packages.jetbrains.team/maven/p/ij/intellij-dependencies`, with any JDK.
- **Commands are one line in the conversation** (`image/final/mods/quiet-tools`, added by `session.sh` with `--plugin-dir` to an interactive
  `claude`; `SANDBOX_QUIET_COMMANDS=false` turns it off; the user asked, 2026-12-31). Claude Code's own `/focus` was rejected: it needs the
  fullscreen renderer, whose copied text has trailing spaces in IntelliJ. The mod draws a finished `Bash` call as its description and drops
  its result, with two `ui.render` hooks (`ToolUse`, `ToolResult`). It leaves alone what is running, failed or interrupted, every other
  tool, and the Ctrl+O view (`isExpanded`). Tested with real sessions in a pseudo-terminal, with and without it (Claude Code 2.1.358).
- **`TERM` is `xterm-256color` when the host's terminal has 256 colours, else `xterm`** (`terminal_type` in
  `sandbox.sh`, for launch and `attach`), never the host's own value, which the image may have no terminfo
  for. Docker's default `xterm` made Claude round its theme to 16 colours, so backticked text in a prompt
  had no highlight.
- **The final image sets `LANG=C.UTF-8`** (unless the project image set one): Debian sets none, and the
  C locale mangled non-ASCII text in bash, `git` and vim.
- **Claude's temp dir** (`CLAUDE_CODE_TMPDIR`: scratchpads, so its screenshots) is
  `.claude-history/.sandbox-state/tmp`, mounted at its own host path where it can be
  (`mirrored_path` in `sandbox.sh`), and the host's `TERMINAL_EMULATOR`/`TERM_PROGRAM`/`COLORTERM`
  are passed in. Claude prints a file it shows as `[image] <path>`, a link only when it knows the
  terminal (`TERMINAL_EMULATOR=JetBrains-JediTerm` for IntelliJ) - and only an openable one when the
  path exists on the host. Inline pictures are not possible in IntelliJ: Claude Code draws them only in
  kitty/ghostty (kitty graphics) and iTerm2 3.5+.
- **IDE context is a one-way relay** (`SANDBOX_IDE_CONTEXT`, on by default; not on Windows). The plugin's
  websocket (host loopback, token in the host's `~/.claude/ide/<port>.lock`) also lets a client CALL the IDE,
  so the sandbox gets neither the token nor a route to it. `host/ide-relay.py` (host, stdlib only; started by
  `start_ide_relay` for an interactive launch when a lock file's workspace holds the project) is the plugin's
  client: it writes the latest selection to `state.json` in a `mktemp -d` directory mounted read-only (not in
  `.claude-history`, where the sandbox could plant a symlink), dropping any file whose realpath is outside the
  project. `image/final/ide-bridge.mjs` (started by `launch.sh`) is the IDE Claude sees: a websocket MCP server
  on the fixed port 27483 with a lock file of its own, no tools, and `CLAUDE_CODE_SSE_PORT` in the container's
  environment - which skips Claude's check that the IDE is an ancestor process, and reaches `attach`. Its
  `serverInfo.name` is the plugin's, as Claude asks any other IDE for diagnostics around every edit. The relay
  sends `ide_connected` with the launcher's pid, so the plugin can find the terminal tab. The plugin loses the
  selection there is at connect (it sends it before its server is connected; Claude on the host misses it
  too). With two sessions, both get the selection; an @-mention goes to the one last prompted (`promptedAt`
  in Claude's undocumented `sessions/<pid>.json`). Full IDE integration (diffs, diagnostics) was rejected: it is a channel into the host IDE. Tested with
  a fake IDE, a scratch sandbox and the real Claude against a mock API; against the real plugin, only the
  connection.
- **Browser sign-in is a relay too** (`SANDBOX_BROWSER_LOGIN`, on by default; not on Windows). Claude's
  `/login` uses its automatic flow (a callback to `http://localhost:<random port>/callback`) only when it can
  open a browser: a display, or `BROWSER` - which alone is enough, even with no display (checked with
  2.1.346). So the sandbox's `BROWSER` is `image/final/open-browser.sh`, which writes the URL into a `mktemp -d`
  directory mounted read-write (outside `.claude-history`); `host/login-relay.py` (`start_login_relay`,
  interactive launches) reads each request without following links, opens it ONLY if it is Claude Code's own
  sign-in (pinned client id and authorize URLs - a Claude release that changes them falls back to the paste
  flow), listens on that port on the host's loopback (Host header checked), and forwards the browser's
  `/callback` with `docker exec <cid from the cidfile> curl` (Claude's server is on the container's loopback,
  and a running container can't publish a port). The browser gets only a redirect to an Anthropic host or a
  page of the relay's own: Claude answers a FAILED exchange with a 200 ("Sign-in was canceled or failed"), a
  wrong `state` aborts its login. The relay's output is dropped (it would land in Claude's TUI);
  `SANDBOX_LOGIN_DEBUG=<file>` keeps it. Tested end to end with a fake browser and a fake code; a real sign-in
  only by the user.
- **Shared skills are managed skills** (`image/final/skills/` → `/etc/claude-code/.claude/skills`), which Claude
  loads by itself (checked with 2.1.358; its docs don't mention the Linux path, so check again if one goes missing).
  Not a plugin (the installed copy lives in `.claude-history` and goes stale) and not `~/.claude/skills` (a volume).
  A project learns when to use one from a rule in `rules/CLAUDE.md`, which `update` delivers through the import: so
  a new shared skill needs a rule there, not a step in `add_release_content`. One that is only about the sandbox gets a line in the
  entrypoint's note (`write_claude_note`) instead: `sandbox-config`, which points to the README's sections rather than repeating them, so its
  headings must match. The other is `token-usage`, whose script
  (`token-usage.py`) counts each response once (transcripts repeat its usage 2-3 times) and skips the symlinked
  project directory. Its `PRICES` table is by hand: add new models. Its costs were within 6% of Claude's own
  `cost-state` records over 259 sessions, always under (some requests are not in the transcripts).
- **History retention** is `SANDBOX_HISTORY_DAYS` in `sandbox.conf` (default 14) → Claude's
  `cleanupPeriodDays`, validated on the host so a typo fails loudly.
- **`sandbox.conf` has only what differs from the defaults** (2.0.0). The template used to list every setting with its default, so every
  project froze the defaults of the day it was set up, and a better one never reached it. The README's table is the reference.
- **Old images of the nested Docker go at each start** (2.0.0, `image/final/prune-images.sh`, in the background from the entrypoint, as that
  is the only place that runs once per container with the daemon up). `daemon.json` only limits the build cache, and images were 49 of the
  54 GB in Diurnal's volume. By `Metadata.LastTagTime`, when the image was built or pulled in this sandbox: `docker image prune --filter
  until=` goes by when it was MADE, so it would delete a month-old database image at every launch. Containers and volumes are left alone,
  as they can hold data. Nothing cleans the HOST's volumes of a project that was moved or renamed: remove those by hand.
- **The guard for RELEASE_NOTES.md is optional** (2.0.0, `rules/hooks/optional/`): only the projects whose maintainer writes those notes
  want it. It is here rather than in code-quality-config because the host runs it, and only this submodule is read-only in a sandbox.

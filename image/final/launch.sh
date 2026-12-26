#!/usr/bin/env bash
# Tiny wrapper run as the `dev` user by the entrypoint: recover Claude's login if
# it was lost, run the per-open setup (only for interactive sessions, gated via
# RUN_SETUP), then exec the real command.
set -uo pipefail

# ── Recover Claude's login/onboarding from a sandbox-managed snapshot ─────────
# Claude's login lives in TWO files under `$CLAUDE_CONFIG_DIR`:
#   • `.claude.json`        — onboarding + account (no `hasCompletedOnboarding`/
#                             account ⇒ login/onboarding prompt)
#   • `.credentials.json`   — the OAuth tokens (missing/empty ⇒ forced login; this
#                             is the file that ACTUALLY gates login)
# Both are rewritten atomically (write-temp + rename). The sandbox is torn down
# with a short `docker stop` grace, so a hard SIGKILL can interrupt a rename and
# leave a file MISSING — and there is otherwise NO fallback for `.credentials.json`
# at all, so that single lost file forces a fresh login no matter how healthy the
# rest of the state is. (Claude also keeps `.claude.json` copies under `backups/`,
# but those are themselves frequently truncated to a `{firstStartTime}` stub by the
# same interrupted-write, so they are NOT a reliable source.)
#
# So the sandbox keeps its OWN known-good snapshot of both files in
# `.sandbox-state/` (persisted on the same volume). Each launch we (1) restore
# either file from the snapshot when the live copy is absent/empty/stripped, then
# (2) once the live state is healthy, refresh the snapshot — so the next launch
# always has last-good login + tokens to fall back to. Cheap no-op when healthy.
# (Belt-and-braces with the longer teardown grace in sandbox.sh, which makes the
# loss less likely in the first place.)
CCD="${CLAUDE_CONFIG_DIR:-${HOME}/.claude}"
CFG="${CCD}/.claude.json"
CRED="${CCD}/.credentials.json"
SNAP="${CCD}/.sandbox-state"
CFG_SNAP="${SNAP}/claude.json.bak"
CRED_SNAP="${SNAP}/credentials.json.bak"
ONBOARDED='"hasCompletedOnboarding"[[:space:]]*:[[:space:]]*true'
mkdir -p "${SNAP}"

config_ok()  { grep -Eq "${ONBOARDED}" "${CFG}"  2>/dev/null; }
# A healthy credentials file is present and non-trivial (the OAuth token blob is
# hundreds of bytes; treat an empty or near-empty file as lost).
cred_ok()    { [[ -s "${CRED}" ]] && grep -q 'claudeAiOauth' "${CRED}" 2>/dev/null; }

# (1a) Restore `.claude.json`: prefer our own (full) snapshot, then fall back to
#      Claude's own backups (skipping the stubs that lost the onboarding marker).
if ! config_ok; then
  if grep -Eq "${ONBOARDED}" "${CFG_SNAP}" 2>/dev/null; then
    cp -p "${CFG_SNAP}" "${CFG}" && echo "[sandbox] restored Claude onboarding from snapshot"
  else
    # shellcheck disable=SC2045  # need newest-first (mtime) order; backup names have no spaces/globs
    for bak in $(ls -t "${CCD}"/backups/.claude.json.backup.* 2>/dev/null); do
      if grep -Eq "${ONBOARDED}" "${bak}"; then
        cp -p "${bak}" "${CFG}" && echo "[sandbox] restored Claude onboarding from $(basename "${bak}")"
        break
      fi
    done
  fi
fi

# (1b) Restore `.credentials.json` (the login tokens) from our snapshot.
if ! cred_ok && [[ -s "${CRED_SNAP}" ]]; then
  cp -p "${CRED_SNAP}" "${CRED}" && echo "[sandbox] restored Claude login tokens from snapshot"
fi

# (2) Snapshot helper: copy any healthy live file to its backup. Only snapshots
#     healthy files, so a broken live copy never overwrites a good snapshot.
snapshot_now() {
  config_ok && cp -p "${CFG}"  "${CFG_SNAP}"  2>/dev/null
  cred_ok   && cp -p "${CRED}" "${CRED_SNAP}" 2>/dev/null
  return 0
}
snapshot_now   # immediate: capture whatever good state we already have

# (3) Keep the snapshot fresh FOR THE DURATION of an interactive session. A
#     startup-only snapshot has a hole: a login made this session is only captured
#     on the NEXT clean launch, so a fresh login that is then hard-killed is lost —
#     forcing login again. A lightweight background poll closes that hole: seconds
#     after you log in (or Claude rotates the OAuth token) the good files are
#     copied to `.sandbox-state`, so ANY later kill — even an abrupt SIGKILL that
#     skips the teardown grace entirely — is recoverable on the next launch. The
#     watcher is a child of this session; it dies with the container. Gated on
#     RUN_SETUP (set only for interactive TTY sessions) so quick `run <cmd>`
#     invocations don't spawn it.
if [[ "${RUN_SETUP:-0}" = "1" ]]; then
  ( while sleep 15; do snapshot_now; done ) &
fi

# ── Re-assert the settings every sandbox session wants ───────────────────────
# Four Claude user settings (settings.json under CLAUDE_CONFIG_DIR), none of
# which has a CLI flag that covers every launch path:
#   • `remoteControlAtStartup` — "Start Remote Control bridge automatically each
#     session". SANDBOX_REMOTE_CONTROL (sandbox.conf; validated by sandbox.sh) sets
#     it, on by default.
#   • `daemonColdStart=transient` — spawns the background bridge for this login
#     session without the interactive "install it persistently?" prompt, so it
#     also works for non-TTY sessions.
#   • `permissions.defaultMode=bypassPermissions` — permission prompts off by
#     DEFAULT. The entrypoint only passes --dangerously-skip-permissions to the
#     bare `claude` it starts when given no command, so a `shell` session that
#     then runs claude by hand (or any nested invocation) would otherwise be back
#     to prompting. Safe for the same reason the flag is: the sandbox is
#     disposable and only /work is mounted from the host.
#   • `cleanupPeriodDays` — session transcripts and their side-car dirs
#     (file-history, tool results) older than this many days are deleted at
#     startup, so ai-sandbox-configuration/.claude-history does not grow without
#     bound. Memory (projects/*/memory) and settings are not session data and are
#     kept. SANDBOX_HISTORY_DAYS (sandbox.conf; validated by sandbox.sh) sets it,
#     14 by default.
# Because that file lives in the persisted volume (not the image), we re-assert
# on every launch rather than baking it into the Dockerfile (the volume mount
# would shadow anything the image wrote there). The jq merge preserves any other
# keys and is a cheap no-op once set.
SETTINGS="${CCD}/settings.json"
HISTORY_DAYS="${SANDBOX_HISTORY_DAYS:-14}"
[[ "${HISTORY_DAYS}" =~ ^[1-9][0-9]*$ ]] || HISTORY_DAYS=14
REMOTE_CONTROL="${SANDBOX_REMOTE_CONTROL:-true}"
[[ "${REMOTE_CONTROL}" == "false" ]] || REMOTE_CONTROL=true
if command -v jq >/dev/null 2>&1; then
  base='{}'
  [[ -s "${SETTINGS}" ]] && jq -e . "${SETTINGS}" >/dev/null 2>&1 && base="$(cat "${SETTINGS}")"
  if ! printf '%s' "${base}" \
        | jq -e --argjson days "${HISTORY_DAYS}" --argjson remote "${REMOTE_CONTROL}" \
            '.remoteControlAtStartup == $remote and .daemonColdStart == "transient"
             and .permissions.defaultMode == "bypassPermissions"
             and .cleanupPeriodDays == $days' >/dev/null 2>&1; then
    tmp="${SETTINGS}.tmp.$$"
    if printf '%s' "${base}" \
         | jq --argjson days "${HISTORY_DAYS}" --argjson remote "${REMOTE_CONTROL}" \
             '.remoteControlAtStartup = $remote
              | .daemonColdStart = "transient"
              | .permissions.defaultMode = "bypassPermissions"
              | .cleanupPeriodDays = $days' > "${tmp}" 2>/dev/null; then
      mv -f "${tmp}" "${SETTINGS}" \
        && echo "[sandbox] asserted sandbox defaults (Remote Control at startup: ${REMOTE_CONTROL}, permissions bypassed, ${HISTORY_DAYS}-day history)"
    else
      rm -f "${tmp}"
      echo "[sandbox] WARN: could not update ${SETTINGS} with the sandbox defaults" >&2
    fi
  fi
fi

# ── No copy on select in IntelliJ's terminal ─────────────────────────────────
# Claude copies text as it is highlighted (`copyOnSelect`, in .claude.json, on by default). With no
# clipboard program in the sandbox it asks the terminal to do it (the OSC 52 escape), which IntelliJ's
# ignores: nothing is copied, and every highlight shows "sent N chars via OSC 52 - if paste fails, ...".
# So it is off there; IntelliJ's own copy (Ctrl+C, right click) works on the highlighted text either way.
# (Only the fullscreen renderer selects text itself, and IntelliJ gets the classic one unless /tui says
# otherwise - see below.)
# Not in other terminals, as many do honour OSC 52, and only while it is unset: one set in Claude's
# /config (Copy on select) is kept. Not before Claude has made the file, which is onboarding's to create.
if [[ "${TERMINAL_EMULATOR-}" == "JetBrains-JediTerm" ]] && config_ok && command -v jq >/dev/null 2>&1 \
     && jq -e '.copyOnSelect == null' "${CFG}" >/dev/null 2>&1; then
  tmp="${CFG}.tmp.$$"
  # Copied first, so that the new file has the old one's mode.
  if cp -p "${CFG}" "${tmp}" && jq '.copyOnSelect = false' "${CFG}" > "${tmp}" && mv -f "${tmp}" "${CFG}"; then
    echo "[sandbox] turned off Claude's copy on select, which IntelliJ's terminal does not support (/config turns it back on)"
  else
    rm -f "${tmp}"
    echo "[sandbox] WARN: could not turn off Claude's copy on select in ${CFG}" >&2
  fi
fi

# ── The classic renderer in IntelliJ's terminal ──────────────────────────────
# Claude's fullscreen renderer (the alternate screen, on by default through a feature flag) paints every
# cell of the screen, blanks included, so a selection in IntelliJ's terminal takes in all the padding
# around the text and a copy pastes lines of trailing spaces. The classic renderer writes into the
# ordinary scrollback, where selecting and copying text works as in any shell. So in IntelliJ, Claude
# starts with CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN - exported, so a `claude` started from a `shell`
# session gets it too - unless the `tui` setting is set: a renderer chosen with `/tui fullscreen` (or
# `/tui default`) is kept. Not in other terminals, whose selection may cope with fullscreen.
if [[ "${TERMINAL_EMULATOR-}" == "JetBrains-JediTerm" && -z "${CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN-}" ]] \
     && ! { command -v jq >/dev/null 2>&1 && jq -e 'has("tui")' "${SETTINGS}" >/dev/null 2>&1; }; then
  export CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN=1
fi

# ── The host's git settings ──────────────────────────────────────────────────
# sandbox.sh leaves a sanitised copy of the host's global git config (and global ignore file) in
# .sandbox-state on every launch: see export_git_config there for what is left out and why. Installed
# as ordinary files in the container, so a `git config --global` in a session works and lasts as long
# as the container; before the setup below, whose submodule init runs git. A repository's own
# .git/config still takes precedence over these.
if [[ -f "${SNAP}/host-gitconfig" ]]; then
  cp "${SNAP}/host-gitconfig" "${HOME}/.gitconfig" \
    || echo "[sandbox] WARN: could not install the host's git config" >&2
fi
if [[ -f "${SNAP}/host-gitignore" ]]; then
  mkdir -p "${HOME}/.config/git" && cp "${SNAP}/host-gitignore" "${HOME}/.config/git/ignore" \
    || echo "[sandbox] WARN: could not install the host's global git ignore file" >&2
fi

# ── Claude's per-project state, under the host path's key too ────────────────
# Claude keys three things by its working directory, resolved through symlinks: the session directory
# (projects/<path with every non-alphanumeric as "-">), the per-project entry in .claude.json (trust,
# per-project settings, the last session) and the `project` field of each history.jsonl line (the
# up-arrow prompt history). Every earlier launch ran in /work, so they are all /work's; now the
# entrypoint runs Claude in the project's host path where it can (SANDBOX_WORKDIR), and it would start
# with no sessions to `continue` or `resume`. So, without moving or rewriting any of /work's:
#   • projects/<host key> becomes a symlink to projects/-work, which stays the one real directory. A
#     checkout that moves on the host gets a new key, linked to the same sessions in turn; and an
#     older ai-sandbox, in /work, still finds every session, including the ones made since.
#   • .claude.json's "/work" entry is copied to the host path, once, when the host path has none (with a
#     backup of the file first, in .sandbox-state).
#   • history.jsonl is left alone: up-arrow offers this path's prompts only, so earlier ones are not
#     offered again. Rewriting the shared file isn't worth that.
# A key that already exists as a real directory is left as it is (with a warning): it is sessions made
# some other way, and merging them is a job for a person.
link_project_state() {
  local cwd key projects="${CCD}/projects" tmp link
  cwd="$(pwd -P)"
  [[ "${cwd}" != /work ]] || return 0
  key="${cwd//[^a-zA-Z0-9]/-}"
  if ((${#key} > 200)); then
    # Claude shortens a longer one with a hash of its own, which can't be worked out here.
    echo "[sandbox] WARN: ${cwd} is too long a path to link to earlier sessions - start them with" \
         "'cd /work && claude --resume'" >&2
    return 0
  fi
  mkdir -p "${projects}/-work"
  if [[ -L "${projects}/${key}" || ! -e "${projects}/${key}" ]]; then
    link="$(readlink "${projects}/${key}" 2>/dev/null)" || link=""
    if [[ "${link}" != "-work" ]]; then
      ln -sfn -- -work "${projects}/${key}" \
        && echo "[sandbox] linked Claude's sessions for ${cwd} to those of /work"
    fi
  else
    echo "[sandbox] WARN: ${projects}/${key} is a directory of its own, so its sessions and /work's are" \
         "kept apart (move its files into projects/-work and remove it to join them)" >&2
  fi
  command -v jq >/dev/null 2>&1 || return 0
  jq -e --arg cwd "${cwd}" '.projects["/work"] != null and .projects[$cwd] == null' "${CFG}" \
    >/dev/null 2>&1 || return 0
  [[ -f "${SNAP}/claude.json.before-host-path" ]] || cp -p "${CFG}" "${SNAP}/claude.json.before-host-path"
  tmp="${CFG}.tmp.$$"
  if jq --arg cwd "${cwd}" '.projects[$cwd] = .projects["/work"]' "${CFG}" > "${tmp}" 2>/dev/null; then
    mv -f "${tmp}" "${CFG}" && echo "[sandbox] copied Claude's /work project settings to ${cwd}"
  else
    rm -f "${tmp}"
    echo "[sandbox] WARN: could not copy Claude's /work project settings to ${cwd}" >&2
  fi
}
link_project_state

if [[ "${RUN_SETUP:-0}" = "1" ]]; then
  /usr/local/bin/sandbox-setup.sh || true
fi

# ── The host IDE's open file and selection ───────────────────────────────────
# Where sandbox.sh passes them in (SANDBOX_IDE: see start_ide_relay there), the stand-in IDE that hands
# them to Claude. Claude finds it by its lock file and CLAUDE_CODE_SSE_PORT, and looks for 30s, so nothing
# here waits for it. The lock files of earlier containers go first: no other sandbox shares this
# ~/.claude, and a pid in one could by now be some other process's.
rm -f "${CCD}"/ide/*.lock
if [[ -n "${SANDBOX_IDE-}" ]]; then
  sandbox-ide-bridge.mjs </dev/null >/tmp/sandbox-ide-bridge.log 2>&1 &
fi

# ── The paste-image channel ──────────────────────────────────────────────────
# `sandbox.sh paste-image` (on the host) saves the clipboard's image where the sandbox sees it; the
# channel sandbox-paste-channel.mjs (paste-channel.mjs) pushes each new one into the running session, so
# Claude gets it without a Ctrl+V of its path. A channel is an MCP server Claude starts itself. Loaded
# as an approved channel PLUGIN - sandbox-paste@ai-sandbox, from the image's own plugin marketplace,
# approved by the image's /etc/claude-code/managed-settings.json - because a plain server of our own
# needs --dangerously-load-development-channels, which Claude asks to confirm at every start.
#
# The plugin is installed once into Claude's config (the persisted .claude-history), at user scope; the
# plugin only names the server's path in the image, so a new image needs no reinstall. `--channels` is
# added to an interactive `claude` started here - the bare launch, and the run configurations'
# `claude --dangerously-skip-permissions --continue|--resume` - not to a subcommand (`claude mcp ...`) or
# a `-p` run, and not to a `claude` started by hand in a shell. SANDBOX_PASTE_CHANNEL=false turns it off.
PASTE_PLUGIN=sandbox-paste@ai-sandbox
paste_plugin_installed() {
  jq -e --arg p "${PASTE_PLUGIN}" '.plugins[$p] != null' "${CCD}/plugins/installed_plugins.json" >/dev/null 2>&1
}
if [[ "${SANDBOX_PASTE_CHANNEL:-true}" == "true" && "${1-}" == claude && "${2--}" == -* ]] \
     && [[ " ${*:2} " != *" -p "* && " ${*:2} " != *" --print "* ]]; then
  if ! paste_plugin_installed; then
    claude plugin marketplace add /usr/local/share/ai-sandbox/claude-plugins >/dev/null 2>&1
    claude plugin install "${PASTE_PLUGIN}" >/dev/null 2>&1
    if paste_plugin_installed; then
      echo "[sandbox] installed the paste-image channel plugin (${PASTE_PLUGIN})"
    else
      echo "[sandbox] WARN: could not install the paste-image channel plugin - paste images with Ctrl+V" >&2
    fi
  fi
  set -- claude --channels "plugin:${PASTE_PLUGIN}" "${@:2}"
fi

# ── A steady terminal size in IntelliJ's terminal ────────────────────────────
# Claude can't erase what has scrolled off the screen, so when its terminal is resized it leaves a second
# copy of the end of the conversation in the scrollback; and a tool window collapsed to a few rows while
# Claude works fills it with repeated messages and empty input boxes, until the session is restarted.
# sandbox-steady-terminal.py (steady-terminal.py) sits between the two and holds Claude's output until the
# terminal is a usable size again, so Claude never sees the ones in between. For an interactive `claude`
# started here, as for the channel above; SANDBOX_STEADY_TERMINAL=false turns it off.
if [[ "${TERMINAL_EMULATOR-}" == "JetBrains-JediTerm" && "${SANDBOX_STEADY_TERMINAL:-true}" == "true" ]] \
     && [[ "${1-}" == claude && "${2--}" == -* && " ${*:2} " != *" -p "* && " ${*:2} " != *" --print "* ]]; then
  set -- sandbox-steady-terminal.py "$@"
fi

exec "$@"

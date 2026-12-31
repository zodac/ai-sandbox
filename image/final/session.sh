#!/usr/bin/env bash
# Start one session (Claude, or any command) as the `dev` user, with what each session needs for the
# terminal it is in. Run by launch.sh for the container's first session, and directly by `docker exec`
# for a second Claude in the same sandbox (`sandbox.sh claude`), which must not repeat launch.sh's work
# on the state it shares with the first.
set -uo pipefail

CCD="${CLAUDE_CONFIG_DIR:-${HOME}/.claude}"
SETTINGS="${CCD}/settings.json"

# ── A second session: wait for the first one's setup ─────────────────────────
# SANDBOX_JOIN (set only by `sandbox.sh claude`) is the file to leave this session's pid in: closing its
# terminal tab ends the `docker exec` client but NOT the process in here, so the launcher ends it by that
# pid (`exec` keeps it). Until the first session is about to start, launch.sh may still be restoring the
# login or installing the project's dependencies.
READY=/tmp/sandbox-ready
if [[ -n "${SANDBOX_JOIN-}" ]]; then
  echo "$$" > "${SANDBOX_JOIN}"
  unset SANDBOX_JOIN
  if [[ ! -e "${READY}" ]]; then
    echo "[sandbox] waiting for the sandbox to finish starting up (Ctrl+C to give up)..."
    while [[ ! -e "${READY}" ]]; do sleep 0.5; done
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

# ── A note from the launcher ─────────────────────────────────────────────────
# sandbox.sh leaves one when the image could only be built after it updated the project's packages
# (rebuild_with_new_packages): Claude has to review that change. A new conversation gets it as its first
# prompt, so Claude starts on it at once. A continued or resumed one gets it from the SessionStart hook
# sandbox-launch-notice.sh instead (launch-notice.sh; managed-settings.json), as context for the user's next
# prompt: `--resume` would take a prompt for a session to find, and answering in a long conversation whose
# cache has expired is the user's to start. Whichever gets it removes it. Not for `-p` or a shell, which leave it for the
# next session.
NOTICE="${CCD}/.sandbox-state/launch-notice.txt"
if [[ -s "${NOTICE}" && "${1-}" == claude && "${2--}" == -* ]] \
     && [[ " ${*:2} " != *" -p "* && " ${*:2} " != *" --print "* ]]; then
  if [[ " ${*:2} " =~ \ (-c|--continue|-r|--resume)[\ =] ]]; then
    export SANDBOX_LAUNCH_NOTICE="${NOTICE}"
  else
    notice="$(cat "${NOTICE}")"
    set -- "$@" "${notice}"
    rm -f "${NOTICE}"
  fi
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

# ── Quiet commands ───────────────────────────────────────────────────────────
# Claude Code shows the first lines of every command and of its output between Claude's messages, which
# buries the conversation. Its own focus view needs the fullscreen renderer, whose copied text has trailing
# spaces in IntelliJ (above). So a mod (mods/quiet-tools) draws each finished command as one line, its
# description; Ctrl+O shows them all in full, and a failed one always shows its error. Loaded with
# --plugin-dir, so there is nothing to install in .claude-history. For an interactive `claude` started
# here, as for the channel above; SANDBOX_QUIET_COMMANDS=false turns it off.
if [[ "${SANDBOX_QUIET_COMMANDS:-true}" == "true" && "${1-}" == claude && "${2--}" == -* ]] \
     && [[ " ${*:2} " != *" -p "* && " ${*:2} " != *" --print "* ]]; then
  set -- claude --plugin-dir /usr/local/share/ai-sandbox/mods/quiet-tools "${@:2}"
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

: > "${READY}"
exec "$@"

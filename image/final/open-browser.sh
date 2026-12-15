#!/usr/bin/env bash
# The sandbox's BROWSER (SANDBOX_BROWSER_LOGIN): hands a URL to the host, to open in its browser.
#
# Claude's /login opens the browser only when there is one to open (a display, or BROWSER), and only then
# does it sign in through a callback to a server of its own on localhost, which brings the code back by
# itself; with none, it shows a link to open by hand and asks for the code to be pasted back. sandbox.sh
# sets BROWSER to this when host/login-relay.py runs for the launch: this writes the URL into the relay's
# request directory, and the relay opens it on the host and passes the browser's callback back in here.
#
# The relay opens only Claude Code's own sign-in, so anything else is refused here too, with a failure
# status: whatever asked (gh, a Python script's webbrowser) then shows its URL instead, as it would with no
# browser at all.
set -euo pipefail

url="${1-}"
dir="${SANDBOX_LOGIN_DIR-}"
case "${url}" in
  https://claude.com/cai/oauth/authorize\?* | https://claude.ai/oauth/authorize\?* | \
  https://platform.claude.com/oauth/authorize\?* | https://console.anthropic.com/oauth/authorize\?*) ;;
  *)
    echo "[sandbox] no browser in the sandbox - open this on the host: ${url}" >&2
    exit 1 ;;
esac
if [[ -z "${dir}" || ! -d "${dir}" || ! -w "${dir}" ]]; then
  exit 1
fi

# Written to a dotfile and renamed, so the relay never reads half of one (it reads only `open.*`).
name="$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
printf '%s\n' "${url}" > "${dir}/.${name}"
mv -f "${dir}/.${name}" "${dir}/open.${name}"

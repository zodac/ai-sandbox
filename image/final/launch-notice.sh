#!/usr/bin/env bash
# A SessionStart hook (managed-settings.json): gives a continued or resumed conversation the note that
# sandbox.sh left at launch, once, and shows the user that there is one. session.sh sets
# SANDBOX_LAUNCH_NOTICE to its path for such a session only, and gives a new conversation the note itself.
set -uo pipefail

notice="${SANDBOX_LAUNCH_NOTICE:-}"
[[ -n "${notice}" && -s "${notice}" ]] || exit 0
jq -n --rawfile notice "${notice}" '{
  systemMessage: "The sandbox updated packages in its Dockerfile to be able to start. Claude has the details: ask it to review the change.",
  hookSpecificOutput: { hookEventName: "SessionStart", additionalContext: $notice }
}' && rm -f "${notice}"

---
name: sandbox-config
description: How to change or explain this project's ai-sandbox configuration - sandbox.conf settings, published ports, cache volumes, tools in its Dockerfile, start-up hooks, updating ai-sandbox. Use before editing ai-sandbox-configuration/ or proposing a change to it.
---

# Configuring the project's sandbox

The project's own configuration is in `ai-sandbox-configuration/`. `ai-sandbox/` is a submodule shared by every project: never edit it, as a
change there belongs in its own repository. (In the ai-sandbox repository itself, the README below is at the root.)

## Where each change goes

| To change                                                      | Edit                                                    |
| -------------------------------------------------------------- | ------------------------------------------------------- |
| Ports, cache volumes, npm directories, environment, any switch | `sandbox.conf`                                          |
| A tool, toolchain or system package                            | `Dockerfile`                                            |
| The Android SDK, or Playwright's libraries: a shared layer     | `sandbox.conf`, with their versions in the `Dockerfile` |
| Something to do at every open, as `dev`                        | `setup.d/*.sh`                                          |
| Something to do at every start, as root                        | `entrypoint.d/*.sh`                                     |
| A helper command for sessions                                  | `bin/`                                                  |

## Read only the section you need

The README is long, so don't read all of it. Print one section, by its heading:

```bash
awk -v h="## sandbox.conf" '/^```/ { code = !code } !code && /^##? / { on = ($0 == h) } on' ai-sandbox/README.md
```

- `## sandbox.conf`: every setting, its default and meaning. The project's own file may lack the newer ones; add those that it needs.
- `## The image: its layers`: includes *Optional layers* (Android, Playwright) and *Writing a project Dockerfile*. Complete examples are in `ai-sandbox/examples/`.
- `## Start-up and per-open setup`: what runs when, and the helpers that `setup.d` scripts have.
- `## Persistence`: what survives a relaunch.
- `## Updating versions` and `## Upgrading a project`: the version pins, and moving to a new ai-sandbox release.
- `## Commands`: what `sandbox.sh` can do.

## Before you change anything

- **`sandbox.conf` is normally read-only in a session**, as the host runs it. Show the user the exact lines to change on the host instead.
- **A change takes effect at the next launch, which ends this session.** `sandbox.sh` runs on the host, so ask the user to relaunch, and
  say that `continue` brings the conversation back. Never report a change as working before that.
- In the `Dockerfile`, pin every version, and keep Debian packages between the `# BEGIN DEBIAN PACKAGES` and `# END DEBIAN PACKAGES`
  lines, so that the updates find them.
- Don't loosen the protection (`SANDBOX_PRIVILEGED`, `SANDBOX_SUDO`, `SANDBOX_BLOCK_LOCAL_NETWORK=false`) to solve a problem. Look for the
  narrow setting first (`SANDBOX_DEVICES`, `SANDBOX_LOCAL_NETWORK_ALLOW`, a package in the `Dockerfile`), and leave the choice to the user.

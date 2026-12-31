# Code quality config overrides

How this repository differs from the shared gate and updater of [code-quality-config](../code-quality-config/scripts/README.md):

- `gate.conf`: the Python lint is off until its existing findings are fixed.
- `gate.d/run-configs.sh`: no IntelliJ run configuration may ship to the projects.
- `gate.d/guards.sh`: the tests of the guards that every project gets.
- `update.conf`, `update.d/30-dockerfiles.sh`: the images are updated by the shared step, but the Debian packages by
  [`update_dockerfiles.sh`](../.github/scripts/update_dockerfiles.sh), which projects also run and which knows that a Dockerfile without
  a Debian image of its own builds on this repository's base image.

# syntax=docker/dockerfile:1.29
# The optional `playwright` layer (SANDBOX_LAYERS in sandbox.conf): the system libraries that Playwright's Chromium needs, between the
# shared base and the project's own Dockerfile. The project sets PLAYWRIGHT_VERSION, as it must match its tests.
#
# The browser itself (~150 MB) stays out of the image: the sandbox's setup (image/final/setup.sh) downloads it on first open for a project
# whose tests declare Playwright, and otherwise a session runs `npx playwright@<version> install chromium`. Either way it lands in
# PLAYWRIGHT_BROWSERS_PATH, which a project keeps with the `pw` cache volume (sandbox.conf).

# Always passed by sandbox.sh; the default only keeps Docker from warning that there is none.
ARG BASE_IMAGE=ai-sandbox-base:unset

# The project's version, as in its package.json: 1.66.1
ARG PLAYWRIGHT_VERSION

# ── The package LIST (libnspr4, libnss3, …) ───────────────────────────────────
# The names drift across Debian releases, so Playwright's own `install-deps` works them out, on a copy of the image this layer goes on:
# the packages it marks as manually installed are the list. /var/lib/apt is NOT a cache mount here: it holds those marks, which must start
# from the image's own for the list to be right.
FROM ${BASE_IMAGE} AS playwright-deps
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ARG PLAYWRIGHT_VERSION
# hadolint ignore=DL3008,DL3009
RUN --mount=type=cache,id=playwright-apt-cache,target=/var/cache/apt,sharing=locked --mount=type=cache,id=playwright-npm,target=/root/.npm,sharing=locked \
    apt-get update \
    && apt-mark showmanual | sort > /tmp/before \
    && npx --yes "playwright@${PLAYWRIGHT_VERSION}" install-deps chromium \
    && apt-mark showmanual | sort | comm -13 /tmp/before - > /playwright-packages.txt \
    && test -s /playwright-packages.txt

# ── The layer itself ──────────────────────────────────────────────────────────
# The list is bind-mounted, and a read-only mount is cached by its content: a new Playwright with the same list is a cache hit here.
# Unpinned, the same as `install-deps` itself.
FROM ${BASE_IMAGE}
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008,DL3009
RUN --mount=type=bind,from=playwright-deps,source=/playwright-packages.txt,target=/tmp/playwright-packages.txt --mount=type=cache,target=/var/cache/apt,sharing=locked --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update \
    && xargs -a /tmp/playwright-packages.txt apt-get install -yqq --no-install-recommends

ENV PLAYWRIGHT_BROWSERS_PATH=/home/dev/.cache/ms-playwright

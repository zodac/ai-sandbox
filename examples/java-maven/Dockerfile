# syntax=docker/dockerfile:1.29
# Example project layer: a Java service built with Maven, with a Node frontend, Playwright E2E tests
# and an image/font brand pipeline (taken from Diurnal's sandbox). Copy this directory to
# <project>/ai-sandbox-configuration/ and trim what the project does not use.
#
# Playwright's Chromium OS libraries come from the shared `playwright` layer (SANDBOX_LAYERS in sandbox.conf).
# Added here, on top of it: JDK 26, Maven, and ImageMagick / librsvg / optipng / fonttools / fontconfig.
#
# Layer order: the toolchain COPYs first (rarely move, and a change re-copies everything below), then
# the ENV block, and the most volatile apt pins last. Versions are bumped by `ai-sandbox/sandbox.sh
# update-versions` (FROM tags + the BEGIN/END DEBIAN PACKAGES block).

# The version for the `playwright` layer, which sandbox.sh reads here. sandbox.conf passes the one in the project's
# tests/package.json instead, so this one only applies to a project with no tests yet.
ARG PLAYWRIGHT_VERSION=1.64.1

# The base image to build on - always passed by sandbox.sh; the default only keeps Docker from warning
# that there is none.
ARG BASE_IMAGE=ai-sandbox-base:unset

# ── Toolchain source stages ───────────────────────────────────────────────────
# Each is only mined for its self-contained directory; none of their base OS reaches the image.
FROM eclipse-temurin:26.0.2.1_1-jdk AS jdk
FROM maven:3.10.0-eclipse-temurin-26 AS maven

# ── Runtime: the shared base + this project's toolchains ──────────────────────
FROM ${BASE_IMAGE}
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

COPY --from=jdk   /opt/java/openjdk /opt/java/openjdk
COPY --from=maven /usr/share/maven  /opt/maven

# These reach the session as-is (the entrypoint keeps the environment).
ENV JAVA_HOME=/opt/java/openjdk \
    MAVEN_HOME=/opt/maven \
    PATH=/opt/java/openjdk/bin:/opt/maven/bin:${PATH}

# ── Project + brand tooling ───────────────────────────────────────────────────
# fontconfig: backs the copied-in Temurin JDK (the temurin base image normally supplies it).
# imagemagick + librsvg2-bin + optipng: rasterising the SVG favicon into .ico/.png sizes.
# python3-fonttools: rendering the wordmark glyphs (the distro package: pip is PEP-668 refused).
# hadolint ignore=DL3009
# BEGIN DEBIAN PACKAGES
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -yqq --no-install-recommends \
        fontconfig="2.15.0-2.3" \
        imagemagick="8:7.1.1.43+dfsg1-1+deb13u16" \
        librsvg2-bin="2.60.0+dfsg-1+deb13u1" \
        optipng="0.7.8+ds-1+b1" \
        python3-fonttools="4.57.0-1+deb13u1"
# END DEBIAN PACKAGES

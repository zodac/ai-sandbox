# syntax=docker/dockerfile:1.29
# Example project layer: an Android app built with Gradle (taken from DiceFive's sandbox). Copy this
# directory to <project>/ai-sandbox-configuration/ and adjust the versions to the project's own.
#
# The Android SDK, NDK, emulator (`emulator.sh`) and ImageMagick 7 come from the shared `android` layer, and
# Playwright's Chromium libraries from the `playwright` one (SANDBOX_LAYERS in sandbox.conf). Added here, on
# top of those: JDK 25, ffmpeg and fonttools.

# ── The versions of the shared layers ─────────────────────────────────────────
# sandbox.sh reads these here and passes them to the layers; nothing in this file uses them. They must match
# gradle/android-sdk.properties, or a build downloads what AGP wants instead of using what is baked in.
# code-quality-config's updater moves them, once the project is proven to build with a new version.
#
# compileSdk + compileSdkMinor, as in the name of the SDK package
ARG ANDROID_PLATFORM=37.2
# buildToolsVersion
ARG ANDROID_BUILD_TOOLS=36.0.0
# ndkVersion
ARG ANDROID_NDK=30.0.16248370
# The newest system image of compileSdk's API level
ARG EMULATOR_API=37.2
# The project's Playwright, or any, if it has none and only a session uses it
ARG PLAYWRIGHT_VERSION=1.66.1

# The image to build on - always passed by sandbox.sh; the default only keeps Docker from warning that there
# is none.
ARG BASE_IMAGE=ai-sandbox-base:unset

# ── Toolchain source stage ────────────────────────────────────────────────────
# JDK 25 — self-contained under /opt/java/openjdk, portable onto glibc Debian. LTS: move to a newer
# major only once the project is proven to build on it, and keep it on the same major as the Gradle
# toolchain (gradle/gradle-daemon-jvm.properties), so a sandbox build never has to download a JDK.
FROM eclipse-temurin:25.0.5.1_2-jdk AS jdk

# ── The shared layers + this project's toolchains ─────────────────────────────
FROM ${BASE_IMAGE}
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

COPY --from=jdk /opt/java/openjdk /opt/java/openjdk

# These reach the session as-is (the entrypoint keeps the environment).
ENV JAVA_HOME=/opt/java/openjdk \
    PATH=/opt/java/openjdk/bin:${PATH}

# ── Project tooling ───────────────────────────────────────────────────────────
# ffmpeg: re-encoding / gain-adjusting the app's .ogg sound effects.
# fontconfig: backs the copied-in Temurin JDK (the temurin base image normally supplies it).
# python3-fonttools: font instancing/subsetting (the distro package: pip is PEP-668 refused).
# hadolint ignore=DL3009
# BEGIN DEBIAN PACKAGES
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -yqq --no-install-recommends \
        ffmpeg="7:7.1.6-0+deb13u1" \
        fontconfig="2.15.0-2.3" \
        python3-fonttools="4.57.0-1+deb13u1"
# END DEBIAN PACKAGES

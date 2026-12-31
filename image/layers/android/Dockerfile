# syntax=docker/dockerfile:1.29
# The optional `android` layer (SANDBOX_LAYERS in sandbox.conf): what every Android project's sandbox needs, between the shared
# base and the project's own Dockerfile. The Android SDK, NDK, emulator with a system image and a virtual device (emulator.sh boots it),
# and ImageMagick 7.
#
# The versions that must match a project's code are the PROJECT's: the `ARG`s without a value below, which its own Dockerfile sets
# (`ARG ANDROID_NDK=30.0.16248370`) and sandbox.sh passes on. So a project's update can prove a new version on its own build first. Only
# what no app depends on is pinned here. Projects with the same versions share one image.
#
# No JDK for the session: that is a project's own too, and follows its Gradle toolchain.
#
# About 10 GB of this is downloaded. Each download has a build stage of its own, cached on its own, and is COPY'd in first, in the order of
# how rarely it changes. So a change to one never downloads another again, and a new base only copies them again.
# Plain COPY, not `COPY --link`: on the classic overlay2 image store (the default on a Linux host's Docker Engine) a linked COPY is
# still re-copied once a layer above it changes, so the order is what keeps them cached.

# Always passed by sandbox.sh; the default only keeps Docker from warning that there is none.
ARG BASE_IMAGE=ai-sandbox-base:unset

# ── The project's versions ────────────────────────────────────────────────────
# Each is written as in the name of its SDK package.
# compileSdk with its minor, as from API 37 even a base release has one: 37.2, but 36
ARG ANDROID_PLATFORM
# buildToolsVersion: 36.0.0. An older one than AGP's minimum is replaced by a download at every build
ARG ANDROID_BUILD_TOOLS
# ndkVersion: 30.0.16248370. Without it a release build can't extract native symbols, nor any build strip native libraries
ARG ANDROID_NDK
# The newest system image of compileSdk's API level: 37.0. Google publishes none for most minor releases
ARG EMULATOR_API

# ── Only to create the virtual device: avdmanager is a Java program ───────────
FROM eclipse-temurin:25.0.5.1_2-jdk AS jdk

# ── Download stage: curl + unzip for the stages below ─────────────────────────
# Unpinned on purpose: nothing installed here reaches the image, only what the stages below download with it, and a changed pin would
# download all of that again. Its apt cache mounts have ids of their own, so its unpinned state never mixes with the image's.
FROM debian:13.8 AS fetch
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008,DL3009
RUN --mount=type=cache,id=fetch-apt-cache,target=/var/cache/apt,sharing=locked --mount=type=cache,id=fetch-apt-lib,target=/var/lib/apt,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean \
    && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends \
        ca-certificates curl unzip

# ── Android cmdline-tools (the installer the Android stages below share) ──────
# There is no official image that is just "the Android SDK", so this is a download, checked against the SHA-1 in Google's own manifest
# (https://dl.google.com/android/repository/repository2-3.xml), which names it `cmdline-tools;latest`. The monthly update moves both.
# Extracted with `unzip`, which keeps the executable bits (`jar xf` drops them). A new one rebuilds the three stages below.
FROM fetch AS android-cli
# pipefail is set: the stage inherits fetch's SHELL, which hadolint does not follow.
# hadolint ignore=DL4006
RUN set -eux; \
    curl -fsSL -o /tmp/cmdline-tools.zip \
        "https://dl.google.com/android/repository/commandlinetools-linux-17093898_latest.zip"; \
    echo "004febf4fc1c08a429c3a8bb9811ce5b48c69652  /tmp/cmdline-tools.zip" | sha1sum -c -; \
    mkdir -p /opt/android-sdk/cmdline-tools; \
    unzip -q /tmp/cmdline-tools.zip -d /opt/android-sdk/cmdline-tools; \
    mv /opt/android-sdk/cmdline-tools/cmdline-tools /opt/android-sdk/cmdline-tools/latest; \
    rm -f /tmp/cmdline-tools.zip

# The three stages below install in the same way. `android sdk install` asks nothing. `|| true`, as the `test` lines after it check what
# matters: that the packages are there. `chmod -R a+rX` lets `dev` run what the installer, as root, unpacked without the execute bit for
# other users.

# ── The emulator and its system image (~6 GB) ─────────────────────────────────
# The installer can't pin a revision of these, nor of platform-tools: it is what Google serves on the day the stage is built.
# Google APIs, not Google Play: only the former allows `adb root`, which emulator.sh needs.
FROM android-cli AS android-emulator
ARG EMULATOR_API
RUN set -eux; \
    /opt/android-sdk/cmdline-tools/latest/bin/android sdk install --sdk=/opt/android-sdk \
        "emulator" "system-images;android-${EMULATOR_API};google_apis;x86_64" </dev/null >/dev/null || true; \
    test -x /opt/android-sdk/emulator/emulator; \
    test -d "/opt/android-sdk/system-images/android-${EMULATOR_API}/google_apis/x86_64"; \
    chmod -R a+rX /opt/android-sdk

# ── The NDK (~2.3 GB) ─────────────────────────────────────────────────────────
FROM android-cli AS android-ndk
ARG ANDROID_NDK
RUN set -eux; \
    /opt/android-sdk/cmdline-tools/latest/bin/android sdk install --sdk=/opt/android-sdk \
        "ndk;${ANDROID_NDK}" </dev/null >/dev/null || true; \
    test -d "/opt/android-sdk/ndk/${ANDROID_NDK}"; \
    chmod -R a+rX /opt/android-sdk

# ── The SDK ───────────────────────────────────────────────────────────────────
# The image gets this stage's whole SDK directory (the installer and its state included), but only the packages of the two above.
FROM android-cli AS android-sdk
ARG ANDROID_PLATFORM
ARG ANDROID_BUILD_TOOLS
RUN set -eux; \
    /opt/android-sdk/cmdline-tools/latest/bin/android sdk install --sdk=/opt/android-sdk \
        "platform-tools" "platforms;android-${ANDROID_PLATFORM}" "build-tools;${ANDROID_BUILD_TOOLS}" </dev/null >/dev/null || true; \
    test -x /opt/android-sdk/platform-tools/adb; \
    test -d "/opt/android-sdk/platforms/android-${ANDROID_PLATFORM}"; \
    test -d "/opt/android-sdk/build-tools/${ANDROID_BUILD_TOOLS}"; \
    chmod -R a+rX /opt/android-sdk

# ── ImageMagick 7 (`magick`, for store assets) ────────────────────────────────
# ImageMagick's own AppImage, not Debian's package, so that a project's CI can render with the very same build: it can read these two
# pins from the submodule. Extracted rather than mounted (no FUSE in a container); its AppRun runs the tool named by the link it was
# called through, so a `magick` link is `magick`.
FROM fetch AS imagemagick
ENV IMAGEMAGICK_VERSION=7.1.2-39
ENV IMAGEMAGICK_SHA256=ac41264692adfcb9745cf8d4ef3d0bda0434f1dd7171b86dfad606eb7c787ea1
WORKDIR /opt
# hadolint ignore=DL4006
RUN set -eux; \
    curl -fsSL -o /tmp/magick.AppImage \
        "https://github.com/ImageMagick/ImageMagick/releases/download/${IMAGEMAGICK_VERSION}/ImageMagick-${IMAGEMAGICK_VERSION}-x86_64.AppImage"; \
    echo "${IMAGEMAGICK_SHA256}  /tmp/magick.AppImage" | sha256sum -c -; \
    chmod +x /tmp/magick.AppImage; \
    /tmp/magick.AppImage --appimage-extract > /dev/null; \
    mv /opt/squashfs-root /opt/imagemagick; \
    rm -f /tmp/magick.AppImage; \
    chmod -R a+rX /opt/imagemagick

# ── The layer itself ──────────────────────────────────────────────────────────
FROM ${BASE_IMAGE}
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

COPY --from=android-emulator /opt/android-sdk/emulator       /opt/android-sdk/emulator
COPY --from=android-emulator /opt/android-sdk/system-images  /opt/android-sdk/system-images
COPY --from=android-ndk      /opt/android-sdk/ndk            /opt/android-sdk/ndk
COPY --from=android-sdk      /opt/android-sdk                /opt/android-sdk
COPY --from=imagemagick      /opt/imagemagick                /opt/imagemagick

# The libraries that the emulator and ImageMagick link against and the base doesn't have. Unpinned: Debian removes superseded versions (of libnss3
# often), and a pin in here could only be updated by an ai-sandbox release, which would stop every Android sandbox until then.
# hadolint ignore=DL3008,DL3009
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -yqq --no-install-recommends \
        libfontconfig1 libfreetype6 libfribidi0 libharfbuzz0b libice6 libnspr4 libnss3 libsm6 libx11-6 libxkbfile1

# ANDROID_HOME and ANDROID_SDK_ROOT: AGP reads the former, and some older tools the latter. EMULATOR_API is for emulator.sh.
ARG EMULATOR_API
ENV ANDROID_HOME=/opt/android-sdk \
    ANDROID_SDK_ROOT=/opt/android-sdk \
    EMULATOR_API=${EMULATOR_API} \
    PATH=/opt/android-sdk/cmdline-tools/latest/bin:/opt/android-sdk/platform-tools:${PATH}

# The virtual device is made as `dev`, who boots it, in dev's own ~/.android/avd, which no volume mounts over. Single quotes on purpose:
# the inner bash expands EMULATOR_API from the environment.
# hadolint ignore=SC2016
RUN --mount=type=bind,from=jdk,source=/opt/java/openjdk,target=/opt/java/openjdk \
    ln -s /opt/imagemagick/AppRun /usr/local/bin/magick \
    && magick -version \
    && runuser -u dev -- env HOME=/home/dev JAVA_HOME=/opt/java/openjdk bash -c \
    'echo no | /opt/android-sdk/cmdline-tools/latest/bin/avdmanager create avd \
        -n "sandbox-api${EMULATOR_API}" -k "system-images;android-${EMULATOR_API};google_apis;x86_64" -d pixel_6' \
    && test -d "/home/dev/.android/avd/sandbox-api${EMULATOR_API}.avd"

COPY --chmod=0755 emulator.sh /usr/local/bin/emulator.sh
# Run by entrypoint.sh at every start, before the project's own hooks. The directory first: --chmod applies to one that COPY creates.
RUN mkdir -p /usr/local/share/ai-sandbox/entrypoint.d
COPY --chmod=0755 10-android-sdk-dir.sh /usr/local/share/ai-sandbox/entrypoint.d/10-android-sdk-dir.sh

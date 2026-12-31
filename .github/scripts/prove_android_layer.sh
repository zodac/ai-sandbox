#!/usr/bin/env bash
# ------------------------------------------------------------------------------
# Script Name:  prove_android_layer.sh
#
# Description:  Builds the parts of image/layers/android that this repository pins: the command line tools, by installing a small SDK
#               with them, and ImageMagick. The whole layer, with the emulator and the NDK, is too large for a hosted runner, so
#               build that locally: SANDBOX_CONFIG_DIR=examples/android-gradle PROJECT_DIR=. ./sandbox.sh build
#
# Usage:        .github/scripts/prove_android_layer.sh
#
# Requirements: docker
# ------------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# The versions that the example sets for the layer
pins="$(sed -nE 's/^ARG (ANDROID_[A-Z_]+=[^ ]+)$/\1/p' examples/android-gradle/Dockerfile)"
args=()
while IFS= read -r pin; do args+=(--build-arg "${pin}"); done <<< "${pins}"
for target in android-sdk imagemagick; do
    echo "Building ${target}..."
    docker build --target "${target}" "${args[@]}" image/layers/android
done

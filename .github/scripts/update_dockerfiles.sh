#!/usr/bin/env bash
# ------------------------------------------------------------------------------
# Script Name:  update_dockerfiles.sh
#
# Description:  Updates the versions pinned in the given Dockerfiles. This is what consuming projects run, via
#               `ai-sandbox/sandbox.sh update-versions` (the base's Dockerfile plus the project's own). This repository's own
#               update runs it with --packages-only, as the shared updater does its images (code-quality-config-overrides/update.d/30-dockerfiles.sh).
#               It stands on its own, without code-quality-config: in a project, this repository's copy of that submodule
#               usually isn't checked out.
#
#               It updates (with --packages-only, just the packages: no image is touched):
#                 - every `FROM image:tag` - to the newest tag with the same major and the same suffix,
#                   digits only in between (26.8.2-trixie -> 26.12.1-trixie; never 27.x, -bookworm,
#                   -alpine or an -rc/-ea build). A major bump is a manual, reviewed change.
#                   `FROM ${BASE_IMAGE}` and `FROM <stage>` lines carry no tag, so they are left alone.
#                   A `FROM image:tag@sha256:...` keeps a digest: it is set to the new tag's, or
#                   refreshed on its own when the publisher has rebuilt the same tag. A FROM without one
#                   is not given one.
#                 - the `# syntax=docker/dockerfile:1.29` line, in the same way, except that it keeps its
#                   number of parts (1.29 -> 1.30, never 1.30.0).
#                 - every package in a `# BEGIN DEBIAN PACKAGES` / `# END DEBIAN PACKAGES` block - to
#                   apt's candidate on the file's (just updated) Debian base, with Docker's APT repo added
#                   for the engine packages. A Dockerfile with no `FROM debian:` of its own (a project's,
#                   an example's) is resolved against the shared base's.
#
#               Debian drops a superseded package version from its repositories, so a pin that is
#               never bumped eventually stops installing, and a clean build (the Publish workflow's, or
#               any host without the base image cached) fails with
#               "E: Version '...' for '...' was not found". Run this, then build, then commit.
#
# Usage:        .github/scripts/update_dockerfiles.sh [--packages-only] <Dockerfile>...
#
# Requirements: bash, curl, docker, jq, GNU grep/sed/sort
#
# Exit codes:   0 - success
#               1 - a Dockerfile could not be updated (e.g. a Debian package with no apt candidate)
# ------------------------------------------------------------------------------

# A lookup that fails is handled where it is made (as a condition), by leaving that version alone. That is exactly what SC2310
# flags, so it is disabled file-wide.
# shellcheck disable=SC2310
set -euo pipefail
# inherit_errexit: a command substitution keeps `set -e`, so a function called in one, as in
# `x="$(f)"`, stops at its first failing command instead of carrying on (ShellCheck SC2311).
shopt -s inherit_errexit

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BASE_DOCKERFILE="${REPO_ROOT}/image/base/Dockerfile"

usage() {
    echo "Usage: $(basename "$0") [--packages-only] <Dockerfile>..." >&2
    exit 1
}

# ── Output helpers ────────────────────────────────────────────────────────────

warn() { echo "  ⚠️  ${*}" >&2; }

# ── 1. Docker images (FROM and # syntax=) ────────────────────────────────────────

# Every tag of a Docker Hub image, from the registry API (complete in one response, unlike the
# paginated hub.docker.com listing).
list_tags() {
    local repo="${1}" token
    [[ "${repo}" == */* ]] || repo="library/${repo}"
    token=$(curl -fsSL "https://auth.docker.io/token?service=registry.docker.io&scope=repository:${repo}:pull" | jq -r .token)
    curl -fsSL -H "Authorization: Bearer ${token}" "https://registry-1.docker.io/v2/${repo}/tags/list?n=100000" | jq -r '.tags[]'
}

# The digest a tag points at now: the manifest list's (multi-platform), so the pin is the same on every
# host architecture. From the registry's Docker-Content-Digest header, without pulling anything.
tag_digest() {
    local repo="${1}" tag="${2}" token
    [[ "${repo}" == */* ]] || repo="library/${repo}"
    token=$(curl -fsSL "https://auth.docker.io/token?service=registry.docker.io&scope=repository:${repo}:pull" | jq -r .token)
    curl -fsSI -H "Authorization: Bearer ${token}" \
        -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
        "https://registry-1.docker.io/v2/${repo}/manifests/${tag}" \
        | tr -d '\r' | awk -F': ' 'tolower($1) == "docker-content-digest" { print $2 }' | grep -E '^sha256:[0-9a-f]{64}$'
}

# Picks the highest version from stdin. A Temurin build number (`_10`) is sorted as `+10`, which
# ranks it below a newer patch: 26.0.2_10 < 26.0.2.1_1.
newest() {
    sed 's/_/+/' | sort -V | tail -1 | sed 's/+/_/'
}

update_images() {
    local dockerfile="$1" image tag version suffix major parts latest highest images digest new_digest pinned
    # `|| true`: a Dockerfile whose every FROM is `${BASE_IMAGE}` or a stage has no tagged image at all.
    images=$(grep -oP '^(FROM\s+|#\s*syntax=)\K[^\s:$@]+:[^\s@]+(@sha256:[0-9a-f]+)?' "${dockerfile}" | sort -u || true)
    while IFS=: read -r image tag; do
        [[ -n "${image}" ]] || continue
        # image:tag@sha256:<hex> arrives as image / tag@sha256:<hex> (read splits on the first colon only
        # into `image`; the rest, colons and all, is `tag`).
        digest=""
        if [[ "${tag}" == *@sha256:* ]]; then
            digest="${tag#*@}"
            tag="${tag%%@*}"
        fi
        pinned="${image}:${tag}${digest:+@${digest}}"
        if ! version=$(grep -oE '^[0-9]+([._][0-9]+)*' <<< "${tag}"); then
            echo "  ${image}:${tag} - not a version tag, skipped"
            continue
        fi
        suffix="${tag#"${version}"}"
        major="${version%%[._]*}"
        parts='([._][0-9]+)*'
        # The syntax image has a tag for each number of parts (1, 1.29, 1.29.0): stay with the one that is used.
        [[ "${image}" != docker/dockerfile ]] || parts=$(sed -E 's/^[0-9]+//; s/\.[0-9]+/\\.[0-9]+/g' <<< "${version}")
        latest=$(list_tags "${image}" | grep -E "^${major}${parts}${suffix//./\\.}\$" | newest || true)
        if [[ -z "${latest}" ]]; then
            warn "${image}:${tag} - no matching tags found, skipped"
            continue
        fi
        if highest=$(printf '%s\n%s\n' "${tag}" "${latest}" | newest) && [[ "${highest}" == "${tag}" ]]; then
            latest="${tag}"
        fi
        if [[ -z "${digest}" ]]; then
            if [[ "${latest}" == "${tag}" ]]; then
                echo "  ${image}:${tag} (up-to-date)"
                continue
            fi
            echo "  ${image}: ${tag} → ${latest}"
            sed -i -E "s~^(FROM |#[[:space:]]*syntax=)${image}:${tag//./\\.}\\b~\\1${image}:${latest}~" "${dockerfile}"
            continue
        fi
        # Digest-pinned: the new tag's digest, or the same tag's current one. Not resolvable → no change
        # at all, so a tag is never moved without the digest that goes with it.
        if ! new_digest=$(tag_digest "${image}" "${latest}"); then
            warn "${image}:${latest} - could not resolve its digest, left at ${tag}"
            continue
        fi
        if [[ "${latest}" == "${tag}" && "${new_digest}" == "${digest}" ]]; then
            echo "  ${image}:${tag} (up-to-date)"
            continue
        elif [[ "${latest}" == "${tag}" ]]; then
            echo "  ${image}:${tag} - digest refreshed (the tag was rebuilt): ${new_digest}"
        else
            echo "  ${image}: ${tag} → ${latest} (${new_digest})"
        fi
        sed -i -E "s~^(FROM |#[[:space:]]*syntax=)${pinned//./\\.}\\b~\\1${image}:${latest}@${new_digest}~" "${dockerfile}"
    done <<< "${images}"
}

# ── 2. Debian packages (BEGIN/END DEBIAN PACKAGES blocks) ─────────────────────

update_apt_packages() {
    local dockerfile="$1" base packages candidates package version escaped
    mapfile -t packages < <(awk '/^# BEGIN DEBIAN PACKAGES/ { f = 1 } /^# END DEBIAN PACKAGES/ { f = 0 } f' "${dockerfile}" \
        | grep -oP '^\s+\K[a-z0-9.+-]+(?==")' || true)
    if [[ "${#packages[@]}" -eq 0 ]]; then
        echo "  (no pinned packages)"
        return 0
    fi
    base=$(grep -oP '^FROM\s+\Kdebian:\S+' "${dockerfile}" | tail -1 || true)
    [[ -n "${base}" ]] || base=$(grep -oP '^FROM\s+\Kdebian:\S+' "${BASE_DOCKERFILE}" | tail -1)

    # Docker's APT repo is added the same way the base Dockerfile adds it, for the engine packages.
    # shellcheck disable=SC2016  # expanded inside the container
    candidates=$(docker run --rm "${base}" bash -c '
        set -e
        apt-get update -qq >/dev/null
        DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends ca-certificates curl >/dev/null 2>&1
        curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
        . /etc/os-release
        echo "deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" \
            > /etc/apt/sources.list.d/docker.list
        apt-get update -qq >/dev/null
        apt-cache policy "$@"' _ "${packages[@]}" \
        | awk '/^[a-z0-9]/ { p = $1; sub(/:$/, "", p) } /Candidate:/ && $2 != "(none)" { print p, $2 }')

    # All or nothing: a package with no candidate leaves every pin in this file untouched.
    for package in "${packages[@]}"; do
        if ! grep -q "^${package} " <<< "${candidates}"; then
            echo "  ❌ No apt candidate for '${package}' on ${base} - no packages updated in ${dockerfile}" >&2
            exit 1
        fi
    done

    for package in "${packages[@]}"; do
        version=$(awk -v p="${package}" '$1 == p { print $2 }' <<< "${candidates}")
        escaped="${package//./\\.}"
        escaped="${escaped//+/\\+}"
        if grep -qF " ${package}=\"${version}\"" "${dockerfile}"; then
            echo "  ${package}=${version} (up-to-date)"
        else
            echo "  ${package} → ${version}"
            sed -i -E "s|^([[:space:]]+${escaped}=)\"[^\"]*\"|\\1\"${version}\"|" "${dockerfile}"
        fi
    done
}

# Not best-effort: a package with no apt candidate fails the run, since committing the other bumps would
# still leave a Dockerfile that cannot build. Pass the base first: the others' Debian packages are
# resolved against its (just bumped) Debian release.
# PACKAGES_ONLY (--packages-only) leaves the images alone: for a project whose own update script owns its
# image tags and calls this for the Debian packages only.
update_dockerfiles() {
    local dockerfile
    for dockerfile in "$@"; do
        echo
        echo "📄 ${dockerfile}"
        if [[ "${PACKAGES_ONLY}" -eq 0 ]]; then
            echo "🔍 Images..."
            update_images "${dockerfile}"
        fi
        # After the images: packages are resolved against the (possibly just bumped) Debian base.
        echo "🔍 Debian packages..."
        update_apt_packages "${dockerfile}"
    done
}

# ── Entry point ───────────────────────────────────────────────────────────────

PACKAGES_ONLY=0
if [[ "${1:-}" == "--packages-only" ]]; then
    PACKAGES_ONLY=1
    shift
fi
[[ "$#" -gt 0 && "${1}" != -* ]] || usage
update_dockerfiles "$@"
echo
echo "✅ Done - launch the sandbox (or run 'sandbox.sh build') to prove the new pins install."

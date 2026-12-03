#!/usr/bin/env bash
# ------------------------------------------------------------------------------
# Script Name:  update_dependency_versions.sh
#
# Description:  Updates pinned versions, in one of two modes:
#
#               This repository (no arguments) - every pin it owns:
#                 - the base image's Dockerfile (image/base/Dockerfile), then the examples' Dockerfiles
#                   (examples/*/Dockerfile) and this repo's own sandbox's
#                   (ai-sandbox-configuration/Dockerfile), as described below
#                 - GitHub Actions in .github/workflows (latest stable release tag, best-effort)
#                 - the linters' Docker images, pinned in .github/scripts/lint_*.sh (best-effort)
#                 - the code-quality-config submodule (the linters' rules), to its highest X.Y.Z tag
#                   (best-effort)
#
#               Given Dockerfiles (--dockerfiles) - only those. This is what consuming projects run, via
#               `ai-sandbox/sandbox.sh update-versions` (the base's Dockerfile plus the project's own),
#               and with --packages-only before it, the Debian packages alone (no `FROM` is touched):
#                 - every `FROM image:tag` - to the newest tag with the same major and the same suffix,
#                   digits only in between (26.8.2-trixie -> 26.12.1-trixie; never 27.x, -bookworm,
#                   -alpine or an -rc/-ea build). A major bump is a manual, reviewed change.
#                   `FROM ${BASE_IMAGE}` and `FROM <stage>` lines carry no tag, so they are left alone.
#                   A `FROM image:tag@sha256:...` keeps a digest: it is set to the new tag's, or
#                   refreshed on its own when the publisher has rebuilt the same tag. A FROM without one
#                   is not given one.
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
# Usage:        .github/scripts/update_dependency_versions.sh [--skip-android-gradle]
#               .github/scripts/update_dependency_versions.sh [--packages-only] --dockerfiles <Dockerfile>...
#                 --skip-android-gradle  leave examples/android-gradle alone. The monthly workflow uses
#                                        it: that image is too large to prove on a hosted runner, and an
#                                        unproven bump must not reach a release.
#
# Requirements: bash, curl, docker, git, jq, GNU grep/sed/sort
#               GITHUB_TOKEN (optional) raises the GitHub API rate limit for the Actions lookups.
#
# Exit codes:   0 - success (including a best-effort GitHub Actions step that could not resolve one)
#               1 - a Dockerfile could not be updated (e.g. a Debian package with no apt candidate)
# ------------------------------------------------------------------------------

# The GitHub Actions step is deliberately best-effort under `set -e`: its lookups are invoked as
# conditions (`|| warn`, `|| true`, `if ! is_prerelease`) so one failure never aborts the run. That is
# exactly what SC2310 flags, so it is disabled file-wide (as in the other projects' update scripts).
# shellcheck disable=SC2310
set -euo pipefail
# inherit_errexit: a command substitution keeps `set -e`, so a function called in one, as in
# `x="$(f)"`, stops at its first failing command instead of carrying on (ShellCheck SC2311).
shopt -s inherit_errexit

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BASE_DOCKERFILE="${REPO_ROOT}/image/base/Dockerfile"
WORKFLOWS_DIR="${REPO_ROOT}/.github/workflows"

usage() {
    echo "Usage: $(basename "$0") [--skip-android-gradle]" >&2
    echo "       $(basename "$0") [--packages-only] --dockerfiles <Dockerfile>..." >&2
    exit 1
}

# ── Output helpers ────────────────────────────────────────────────────────────

ok()   { echo "  ✅ ${*}"; }
warn() { echo "  ⚠️  ${*}" >&2; }

# ── curl wrappers ─────────────────────────────────────────────────────────────

if [[ -n "${GITHUB_TOKEN:-}" ]]; then
    github_curl() { curl -fsSL --connect-timeout 10 --max-time 60 -H "Authorization: Bearer ${GITHUB_TOKEN}" "${@}"; }
else
    github_curl() { curl -fsSL --connect-timeout 10 --max-time 60 "${@}"; }
fi

# ── Pre-release filtering ─────────────────────────────────────────────────────
# Nothing that is not a final release may ever be pinned: an unattended monthly bump is exactly where a
# release candidate must not slip in, and upstreams do not always flag their own pre-releases (Apache
# Maven published `maven-3.10.0-rc-1` without GitHub's pre-release flag). A marker only counts as a whole
# token optionally followed by digits: `3.10.0-rc-1` and `1.0.0-alpha2` are rejected, `v1.21.0` is not.
PRERELEASE_MARKERS='alpha|beta|rc|cr|snapshot|milestone|preview|pre|ea|nightly|canary|dev|unstable|m[0-9]+'

is_prerelease() {
    local version="${1,,}"
    [[ "${version}" =~ (^|[^a-z0-9])(${PRERELEASE_MARKERS})[0-9]*([^a-z0-9]|$) ]]
}

# Echoes the latest STABLE release tag of a GitHub repo (empty if none could be resolved).
# `releases/latest` only skips releases the project remembered to flag, so an unflagged pre-release falls
# back to the highest-VERSIONED stable entry (sort -V, not date order: a backport cut after a newer release
# is the most recent one while being the lower version, and would walk the pin backwards).
latest_stable_github_release() {
    local repo="${1}" tag
    tag=$(github_curl "https://api.github.com/repos/${repo}/releases/latest" | jq -r '.tag_name // empty') || tag=""
    if [[ -n "${tag}" ]] && ! is_prerelease "${tag}"; then
        printf '%s\n' "${tag}"
        return 0
    fi
    [[ -n "${tag}" ]] && warn "Ignoring pre-release '${tag}' offered as ${repo}'s latest release"

    github_curl "https://api.github.com/repos/${repo}/releases?per_page=100" \
        | jq -r '.[] | select(.draft == false and .prerelease == false) | .tag_name // empty' \
        | while IFS= read -r candidate; do is_prerelease "${candidate}" || printf '%s\n' "${candidate}"; done \
        | sort -V | tail -1
}

# ── 1. Docker images (FROM image:tag) ─────────────────────────────────────────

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
    local dockerfile="$1" image tag version suffix major latest highest images digest new_digest pinned
    # `|| true`: a Dockerfile whose every FROM is `${BASE_IMAGE}` or a stage has no tagged image at all.
    images=$(grep -oP '^FROM\s+\K[^\s:$@]+:[^\s@]+(@sha256:[0-9a-f]+)?' "${dockerfile}" | sort -u || true)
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
        latest=$(list_tags "${image}" | grep -E "^${major}([._][0-9]+)*${suffix//./\\.}\$" | newest || true)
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
            sed -i "s|^FROM ${image}:${tag//./\\.}\\b|FROM ${image}:${latest}|" "${dockerfile}"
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
        sed -i "s|^FROM ${pinned//./\\.}\\b|FROM ${image}:${latest}@${new_digest}|" "${dockerfile}"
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

# ── 3. GitHub Actions ─────────────────────────────────────────────────────────
# Every `uses: owner/repo@version` in the workflows, moved to that action's latest stable release tag.
# Best-effort: an action that cannot be resolved (rate limit, no releases) is warned and left unchanged.

update_github_actions() {
    echo
    echo "🔍 Updating GitHub Actions versions..."

    local action_refs=() ref action current_version latest_version workflow
    mapfile -t action_refs < <(
        grep -rhoP 'uses:\s+\K[a-zA-Z0-9._-]+/[a-zA-Z0-9._-]+@\S+' "${WORKFLOWS_DIR}"/*.yml | sort -u || true
    )
    if [[ "${#action_refs[@]}" -eq 0 ]]; then
        echo "  No action references found."
        return 0
    fi

    for ref in "${action_refs[@]}"; do
        action="${ref%@*}"
        current_version="${ref#*@}"
        latest_version=$(latest_stable_github_release "${action}" || true)

        if [[ -z "${latest_version}" ]]; then
            warn "Could not fetch a stable version for ${action}, skipping"
        elif [[ "${current_version}" == "${latest_version}" ]]; then
            echo "  ${action}@${latest_version} (up-to-date)"
        else
            echo "  ${action}: ${current_version} → ${latest_version}"
            for workflow in "${WORKFLOWS_DIR}"/*.yml; do
                sed -i "s|${action}@${current_version//./\\.}\\b|${action}@${latest_version}|g" "${workflow}"
            done
        fi
    done

    ok "GitHub Actions updated in .github/workflows"
}

# ── 4. Linter images (.github/scripts/lint_*.sh) ──────────────────────────────
# Each linter's Docker image, pinned in its lint script (one place for the CI and a local run to share), moved
# to the linter's latest stable GitHub release - markdownlint-cli2 publishes none, so its highest stable tag -
# once that Docker Hub tag exists. actionlint's release vX.Y.Z is the image X.Y.Z; the others' images keep the v.
# Best-effort, like the GitHub Actions: an image that cannot be resolved is warned and left unchanged.

# update_lint_image <name> <lint script> <pin variable> <image> <GitHub repo> <image tag keeps the v: true|false>
#                   [<versions from: releases|tags>]
update_lint_image() {
    local name="${1}" script="${REPO_ROOT}/${2}" variable="${3}" image="${4}" repo="${5}" keep_v="${6}"
    local source="${7:-releases}" current tag="" latest highest tags

    current=$(grep -oP "^${variable}=\"${image}:\\K[^\"]+" "${script}" || true)
    if [[ -z "${current}" ]]; then
        warn "No ${variable} pin in ${2}, skipping"
        return 0
    fi

    if [[ "${source}" == "tags" ]]; then
        tag=$(github_curl "https://api.github.com/repos/${repo}/tags?per_page=100" | jq -r '.[].name' \
            | while IFS= read -r candidate; do is_prerelease "${candidate}" || printf '%s\n' "${candidate}"; done \
            | sort -V | tail -1 || true)
    else
        tag=$(latest_stable_github_release "${repo}" || true)
    fi
    latest="${tag}"
    [[ "${keep_v}" == "true" ]] || latest="${tag#v}"

    if [[ -z "${latest}" ]]; then
        warn "Could not fetch a stable ${name} version, skipping"
        return 0
    fi
    highest=$(printf '%s\n%s\n' "${current}" "${latest}" | sort -V | tail -1)
    if [[ "${latest}" == "${current}" || "${highest}" == "${current}" ]]; then
        echo "  ${image}:${current} (up-to-date)"
        return 0
    fi
    tags=$(list_tags "${image}") || tags=""
    if ! grep -qxF "${latest}" <<< "${tags}"; then
        warn "${image}:${latest} is not on Docker Hub yet, skipping"
        return 0
    fi

    echo "  ${image}: ${current} → ${latest}"
    sed -i "s|^${variable}=\"${image}:[^\"]*\"|${variable}=\"${image}:${latest}\"|" "${script}"
}

update_lint_images() {
    echo
    echo "🔍 Updating the linters' Docker images..."
    update_lint_image actionlint .github/scripts/lint_workflows.sh ACTIONLINT_IMAGE rhysd/actionlint rhysd/actionlint false
    update_lint_image ShellCheck .github/scripts/lint_shell_scripts.sh SHELLCHECK_IMAGE koalaman/shellcheck koalaman/shellcheck true
    update_lint_image hadolint .github/scripts/lint_dockerfiles.sh HADOLINT_IMAGE hadolint/hadolint hadolint/hadolint true
    update_lint_image markdownlint-cli2 .github/scripts/lint_markdown.sh MARKDOWNLINT_IMAGE davidanson/markdownlint-cli2 \
        DavidAnson/markdownlint-cli2 true tags
}

# ── 5. The code-quality-config submodule ──────────────────────────────────────
# The linters' shared rules, pinned to a release tag of their repository and moved to the highest X.Y.Z tag -
# always a tag, never a branch's newest commit. Only the new tag is fetched (not `--depth 1`, which would turn a
# full clone of the submodule into a shallow one, its history cut at that tag); the monthly workflow lints the tree
# against the new rules before it commits, and its `git add -A` stages the moved submodule.
update_code_quality_config() {
    local dir="${REPO_ROOT}/code-quality-config" url latest current current_commit latest_commit
    echo
    echo "🔍 Updating the code-quality-config submodule..."

    if [[ ! -e "${dir}/.git" ]]; then
        warn "code-quality-config is not checked out (git submodule update --init), skipping"
        return 0
    fi
    url=$(git -C "${REPO_ROOT}" config -f .gitmodules --get submodule.code-quality-config.url)
    # `^{}` lines are an annotated tag's commit; the sort keeps releases only, highest last.
    latest=$(git ls-remote --tags --refs "${url}" | sed 's|.*refs/tags/||' \
        | grep -E '^[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -1 || true)
    if [[ -z "${latest}" ]]; then
        warn "Could not list ${url}'s X.Y.Z tags, skipping"
        return 0
    fi

    if ! git -C "${dir}" fetch --quiet origin "refs/tags/${latest}:refs/tags/${latest}"; then
        warn "Could not fetch code-quality-config ${latest}, skipping"
        return 0
    fi
    current_commit=$(git -C "${dir}" rev-parse HEAD)
    latest_commit=$(git -C "${dir}" rev-parse "refs/tags/${latest}^{commit}")
    if [[ "${current_commit}" == "${latest_commit}" ]]; then
        echo "  code-quality-config ${latest} (up-to-date)"
        return 0
    fi
    # The tag it was on, for the log (a commit between tags, should one ever be checked out by hand, by its hash).
    current=$(git -C "${dir}" describe --tags --exact-match HEAD 2>/dev/null || echo "${current_commit:0:7}")
    git -C "${dir}" -c advice.detachedHead=false checkout --quiet "refs/tags/${latest}"
    echo "  code-quality-config: ${current} → ${latest}"
}

# ── Entry point ───────────────────────────────────────────────────────────────

dockerfiles=(
    "${BASE_DOCKERFILE}"
    "${REPO_ROOT}/examples/java-maven/Dockerfile"
    "${REPO_ROOT}/examples/android-gradle/Dockerfile"
    "${REPO_ROOT}/ai-sandbox-configuration/Dockerfile"
)
PACKAGES_ONLY=0
if [[ "${1:-}" == "--packages-only" ]]; then
    PACKAGES_ONLY=1
    shift
    [[ "${1:-}" == "--dockerfiles" ]] || usage
fi
case "${1:-}" in
    --dockerfiles)
        shift
        [[ "$#" -gt 0 ]] || usage
        update_dockerfiles "$@"
        echo
        echo "✅ Done - launch the sandbox (or run 'sandbox.sh build') to prove the new pins install."
        exit 0
        ;;
    "") ;;
    --skip-android-gradle) unset 'dockerfiles[2]' ;;
    *) usage ;;
esac

update_dockerfiles "${dockerfiles[@]}"
update_github_actions || warn "GitHub Actions update failed, continuing..."
update_lint_images || warn "Linter image update failed, continuing..."
update_code_quality_config || warn "code-quality-config update failed, continuing..."

echo
echo "✅ Dependency version update complete - run './sandbox.sh build' to prove the new pins install,"
echo "   and the .github/scripts/lint_*.sh scripts to prove the tree passes the new linters and rules."

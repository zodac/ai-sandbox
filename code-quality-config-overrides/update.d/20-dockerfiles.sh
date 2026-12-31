# shellcheck shell=bash
# shellcheck disable=SC2154  # TEMP_DIR is set by update.sh
# Every Dockerfile here, the base first: the others' packages are resolved against its Debian release.

add_update dockerfiles "Dockerfiles"

update_dockerfiles() {
    local -a dockerfiles=(image/base/Dockerfile examples/java-maven/Dockerfile examples/android-gradle/Dockerfile ai-sandbox-configuration/Dockerfile)
    # The monthly workflow can't build this one, as it is too large for a hosted runner, so it must not change it either
    [[ "${SKIP_ANDROID_GRADLE:-}" != true ]] || unset 'dockerfiles[2]'
    touch "${TEMP_DIR}/dockerfiles-failed"
    .github/scripts/update_dockerfiles.sh "${dockerfiles[@]}"
    rm "${TEMP_DIR}/dockerfiles-failed"
}

# Unlike the other updates, this one may not fail: committing the rest would release a Dockerfile that can't be built
add_check dockerfiles_updated
dockerfiles_updated() {
    [[ ! -e "${TEMP_DIR}/dockerfiles-failed" ]]
}

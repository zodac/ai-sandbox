# shellcheck shell=bash
# shellcheck disable=SC2154  # TEMP_DIR is set by update.sh
# The Debian packages of every Dockerfile here that pins some, after the shared step has updated the images: most of these build on
# the shared base (`FROM ${BASE_IMAGE}`), so they are resolved against its Debian release, which the shared packages step can't do.

add_update dockerfiles "Debian packages"

update_dockerfiles() {
    touch "${TEMP_DIR}/dockerfiles-failed"
    .github/scripts/update_dockerfiles.sh --packages-only \
        image/base/Dockerfile examples/java-maven/Dockerfile examples/android-gradle/Dockerfile ai-sandbox-configuration/Dockerfile
    rm "${TEMP_DIR}/dockerfiles-failed"
}

# Unlike the other updates, this one may not fail: committing the rest would release a Dockerfile that can't be built
add_check dockerfiles_updated
dockerfiles_updated() {
    [[ ! -e "${TEMP_DIR}/dockerfiles-failed" ]]
}

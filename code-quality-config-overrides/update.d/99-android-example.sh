# shellcheck shell=bash
# The image of the android-gradle example is too large to build on a hosted runner, and a version that isn't proven must not reach a
# release. So a workflow leaves the example as it was: run the update locally for it, and build it there.

add_update android-example "The android-gradle example"

update_android_example() {
    if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
        git checkout --quiet -- examples/android-gradle/Dockerfile
        echo "  Left as it was, as it can't be built here"
    fi
}

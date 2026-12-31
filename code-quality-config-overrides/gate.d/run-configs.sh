# shellcheck shell=bash
# A consuming project's IntelliJ loads every *.run.xml it finds, the submodule's included: one shipped here (1.1.0-1.2.1 shipped this
# repo's own .run/) shadows the project's generated config of the same name with a script path that does not exist there ("Shell script
# not found"). This repo's own configurations live in .idea/runConfigurations/, which only its own checkout reads.

add_step run-configs "No IntelliJ run configurations outside .idea/" '*.run.xml'

step_run_configs() {
    echo "*.run.xml files would load in every consuming project:"
    printf '  %s\n' "${@}"
    return 1
}

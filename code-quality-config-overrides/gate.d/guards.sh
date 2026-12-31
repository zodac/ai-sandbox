# shellcheck shell=bash
# The guards that every consuming project runs before Claude's commands (rules/hooks).

add_step guards "The tests of the organisation's guards" 'rules/hooks/*'

step_guards() {
    rules/hooks/tests/run-hook-tests.sh && rules/hooks/tests/guard-release-notes.sh
}

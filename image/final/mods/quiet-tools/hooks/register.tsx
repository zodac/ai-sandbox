import type { Register } from 'claude-code'

// Bash calls as one dim line, their description, without their output. Everything else is drawn as usual: edits,
// questions, errors, a call that still runs, and the whole transcript of Ctrl+O (isExpanded).
export const register: Register = (on) => {
  on('ui.render', { component: 'ToolUse' }, ($, e, next) => {
    const { tool, input, isExpanded, isErrored, isInterrupted, isRunning } = e.props
    if (tool !== 'Bash' || isExpanded || isErrored || isInterrupted || isRunning) return next(e)
    const { description, command } = input as { description?: string; command?: string }
    const { Text } = $.ui.resolve(e)
    return <Text dimColor maxLines={1}>{`· ${description || command?.split('\n')[0] || 'command'}`}</Text>
  })
  on('ui.render', { component: 'ToolResult' }, ($, e, next) => {
    if (e.props.tool !== 'Bash' || e.props.isExpanded || e.props.isErrored) return next(e)
    const { Box } = $.ui.resolve(e)
    return <Box />
  })
}

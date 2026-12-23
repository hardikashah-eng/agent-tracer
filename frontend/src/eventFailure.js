// Which trace events report a failure. Matches the backend (kinds ending in .error or .failed,
// see backend/usage.py FAILED_KINDS) and the flame chart's error phases, so a failed tool or
// model call (tool.error, llm.error) is flagged the same way everywhere, not only agent.failed.
export function isFailureEvent(event) {
  const kind = typeof event?.kind === 'string' ? event.kind : '';
  const [family, phase] = kind.split('.');
  return family === 'error' || phase === 'error' || phase === 'failed';
}

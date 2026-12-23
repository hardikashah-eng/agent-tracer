// Pure helpers for InvestigationPanel, kept out of the component so node --test can import them.

// The one-line caveat under a report. Most endpoints return flat reports; /api/trials wraps its
// report as {analysis_session_id, report: {..., warning}}, so fall back to the nested report.
export function reportSummary(data) {
  if (!data || typeof data !== 'object') return '';
  const nested = data.report && typeof data.report === 'object' ? data.report : {};
  return data.warning || data.conclusion || nested.warning || nested.conclusion || '';
}

// Load the run list; a successful load clears an earlier load error instead of leaving it on screen.
export async function loadSessions(request, setSessions, setError) {
  try {
    setSessions(await request('/api/sessions'));
    setError('');
  } catch (e) {
    setError(e.message);
  }
}

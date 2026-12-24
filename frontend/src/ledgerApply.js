// "Mark applied" in the Advisor panel. Kept out of the JSX so node:test can check it.

// Readable text for a failed response body: a string `detail`, or the messages of a
// FastAPI validation error (`detail` is a list), else the fallback with the status.
export function applyFailureMessage(body, status) {
  const detail = body?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    const parts = detail.filter(d => typeof d?.msg === 'string').map(d => {
      const field = Array.isArray(d.loc) ? d.loc.filter(p => p !== 'body').join('.') : '';
      return field ? `${field}: ${d.msg}` : d.msg;
    });
    if (parts.length) return parts.join('; ');
  }
  return `Could not record (${status})`;
}

// POST the ledger entry; rejects with a readable message when the server refuses it.
export async function recordApplied({api = '', recommendationId, note = '', planId = null}, fetchImpl = globalThis.fetch) {
  const response = await fetchImpl(`${api}/api/advisor/ledger`, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({recommendation_id: recommendationId, note, plan_id: planId || null})});
  if (!response.ok) throw Error(applyFailureMessage(await response.json().catch(() => ({})), response.status));
  return response.json();
}

// Record, then refresh. Resolves true only when the entry was stored, so the caller
// clears the user's note on success and keeps it (with the error shown) on failure.
export async function applyRecommendation(entry, {refresh, onError, fetchImpl}) {
  try {
    await recordApplied(entry, fetchImpl);
  } catch (e) {
    onError(e.message);
    return false;
  }
  await refresh();
  return true;
}

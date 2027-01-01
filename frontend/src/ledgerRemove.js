// Removing a savings-ledger entry from the Advisor panel. Kept out of the JSX so node:test can check it.

// Message for a failed response: the API's string `detail` when there is one, else the fallback.
export async function failureMessage(response, fallback) {
  const body = await response.json().catch(() => null);
  return typeof body?.detail === 'string' && body.detail.trim() ? body.detail : fallback;
}

// DELETE one ledger entry. Resolves on 2xx; rejects with a readable message otherwise (404, 500, network error).
export async function deleteLedgerEntry(id, {api = '', fetchFn = (...a) => globalThis.fetch(...a)} = {}) {
  const r = await fetchFn(`${api}/api/advisor/ledger/${encodeURIComponent(id)}`, {method: 'DELETE'});
  if (!r.ok) throw Error(await failureMessage(r, `Could not remove ledger entry (${r.status})`));
  return true;
}

// What the panel's × button does: delete, then refresh only on success. On failure the report
// (and so the row) is left as it was and the error is reported, instead of a silent re-analyze.
export async function removeLedgerEntry(id, {api = '', fetchFn, refresh, onError}) {
  try {
    await deleteLedgerEntry(id, {api, fetchFn});
  } catch (e) {
    onError(e?.message || String(e));
    return false;
  }
  await refresh();
  return true;
}

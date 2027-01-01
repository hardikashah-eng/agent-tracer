// Request helpers for SpanLabels: turn a save or delete into {ok} or {error} so a failed
// request (HTTP error or network failure) is shown to the person instead of looking like success.

// FastAPI errors carry `detail` as a string, or as a list of {msg} for request validation (422).
export function errorText(detail, fallback) {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const msgs = detail.map(d => (d && typeof d.msg === 'string' ? d.msg : '')).filter(Boolean);
    if (msgs.length) return msgs.join('; ');
  }
  return fallback;
}

async function send(fetchFn, url, init, fallback) {
  let r;
  try {
    r = await fetchFn(url, init);
  } catch {
    return {error: `${fallback} The server could not be reached.`};
  }
  if (!r || !r.ok) {
    const body = r ? await r.json().catch(() => ({})) : {};
    return {error: errorText(body && body.detail, fallback)};
  }
  return {ok: true};
}

export function saveLabel(base, body, fetchFn = fetch) {
  return send(fetchFn, base, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)}, 'Label not saved.');
}

export function removeLabel(base, id, fetchFn = fetch) {
  return send(fetchFn, `${base}/${encodeURIComponent(id)}`, {method: 'DELETE'}, 'Label not deleted.');
}

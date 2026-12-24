// Turns a failed /diagnosis response into the text the Diagnosis panel shows.
// FastAPI errors carry {"detail": ...}: a string for HTTPException, or a list
// of {loc, msg} items for validation errors. Anything else falls back to the
// status code alone, so raw HTML or proxy pages are never echoed.

const LOCATIONS = new Set(['body', 'query', 'path', 'header', 'cookie']);
const MAX_LENGTH = 300;

function clip(text) {
  return text.length > MAX_LENGTH ? `${text.slice(0, MAX_LENGTH - 1)}…` : text;
}

function itemText(item) {
  if (typeof item === 'string') return item.trim();
  if (!item || typeof item !== 'object') return '';
  const msg = typeof item.msg === 'string' ? item.msg.trim() : '';
  if (!msg) return '';
  const loc = Array.isArray(item.loc) ? item.loc : [];
  const field = loc.filter((part, i) => !(i === 0 && LOCATIONS.has(part)))
    .filter(part => typeof part === 'string' || Number.isInteger(part)).join('.');
  return field ? `${field}: ${msg}` : msg;
}

export function detailText(detail) {
  if (typeof detail === 'string') return clip(detail.trim());
  if (Array.isArray(detail)) return clip(detail.map(itemText).filter(Boolean).join('; '));
  return '';
}

export function diagnosisErrorMessage(status, body) {
  const base = `Diagnosis failed (${status})`;
  const detail = body && typeof body === 'object' && !Array.isArray(body) ? detailText(body.detail) : '';
  return detail ? `${base}: ${detail}` : base;
}

export async function readDiagnosisError(response) {
  let body = null;
  try {
    body = JSON.parse(await response.text());
  } catch {
    body = null;
  }
  return diagnosisErrorMessage(response.status, body);
}

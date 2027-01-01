// Text for the cells of the "Goal & provenance" tab. The values come from caller-supplied telemetry
// (agent.start goal/task, goal_alignment, prompt-message source fields), so any of them can be a JSON
// object or array. React throws on a plain object child, and with no error boundary that blanks the
// whole app, so every cell goes through cellText and renders a string.

export const MAX_CELL_CHARS = 500;

// A string for any telemetry value: strings as-is, numbers and booleans as text, objects and arrays as
// compact JSON, and `fallback` for null, undefined and the empty string. Long text is cut with an explicit truncation marker.
export function cellText(value, fallback = 'Not captured') {
  if (value === null || value === undefined || value === '') return fallback;
  let text;
  if (typeof value === 'string') text = value;
  else if (typeof value === 'object') {
    try { text = JSON.stringify(value); } catch { text = String(value); }
    if (text === undefined) text = String(value);
  } else text = String(value);
  const marker = '… [truncated]';
  return text.length > MAX_CELL_CHARS ? text.slice(0, MAX_CELL_CHARS - marker.length) + marker : text;
}

// The first 12 characters of a content hash, or `fallback`; a numeric or structured hash no longer
// throws on `.slice`.
export function shortHash(value, fallback = 'Not captured') {
  if (value === null || value === undefined || value === '') return fallback;
  return cellText(value, fallback).slice(0, 12);
}

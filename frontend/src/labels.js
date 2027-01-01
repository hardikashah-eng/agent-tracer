// Helpers for human labels on calls: turn what a person typed into a typed label value.
export const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;

export function parseLabelValue(text) {
  const raw = String(text ?? '').trim();
  if (!raw) return {error: 'Enter a value: true/false, a number, or a short category.'};
  if (/^(true|yes|pass|good)$/i.test(raw)) return {value: true};
  if (/^(false|no|fail|bad)$/i.test(raw)) return {value: false};
  if (/^-?\d+(\.\d+)?$/.test(raw)) return {value: Number(raw)};
  if (raw.length > 200) return {error: 'Categories are at most 200 characters.'};
  return {value: raw};
}

export function labelRequest(name, text, comment, callId) {
  const cleanName = String(name ?? '').trim();
  if (!NAME_PATTERN.test(cleanName)) return {error: 'Name: letters, digits, _ . : or -, up to 64 characters.'};
  const parsed = parseLabelValue(text);
  if (parsed.error) return parsed;
  const body = {name: cleanName, value: parsed.value, ...labelTarget(callId)};
  if (comment && comment.trim()) body.comment = comment.trim();
  return {body};
}

// buildSpans (flame.js) names a span whose start event has no call ID `event-<seq>`. The server knows
// no call by that name, so such a span is labelled, and its labels found, by its start event's seq.
const SYNTHETIC_SPAN_ID = /^event-([1-9][0-9]*)$/;

export function labelTarget(spanId) {
  const match = SYNTHETIC_SPAN_ID.exec(String(spanId ?? ''));
  return match ? {seq: Number(match[1])} : {call_id: spanId};
}

// Query string for GET .../labels: by call when the span has a call ID, else the whole session (filter with labelsFor).
export function labelsQuery(spanId) {
  const target = labelTarget(spanId);
  return 'seq' in target ? '' : `?call_id=${encodeURIComponent(target.call_id)}`;
}

export function labelsFor(labels, spanId) {
  const target = labelTarget(spanId);
  return (Array.isArray(labels) ? labels : []).filter(l => 'seq' in target
    ? l?.target?.type === 'event' && l.target.seq === target.seq
    : l?.target?.call_id === target.call_id);
}

export function labelText(label) {
  const v = label.value === true ? '✓ true' : label.value === false ? '✗ false' : String(label.value);
  return `${label.name}: ${v}${label.comment ? ` — ${label.comment}` : ''}`;
}

// Helpers for human labels on calls: turn what a person typed into a typed label value.
export const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;

export function parseLabelValue(text) {
  const raw = String(text ?? '').trim();
  if (!raw) return {error: 'Enter a value: true/false, a number, or a short category.'};
  if (/^(true|yes|pass|good)$/i.test(raw)) return {value: true};
  if (/^(false|no|fail|bad)$/i.test(raw)) return {value: false};
  // Plain decimals, including a leading-dot fraction such as .5 or -.25.
  if (/^-?(\d+(\.\d+)?|\.\d+)$/.test(raw)) return {value: Number(raw)};
  if (raw.length > 200) return {error: 'Categories are at most 200 characters.'};
  return {value: raw};
}

export function labelRequest(name, text, comment, callId) {
  const cleanName = String(name ?? '').trim();
  if (!NAME_PATTERN.test(cleanName)) return {error: 'Name: letters, digits, _ . : or -, up to 64 characters.'};
  const parsed = parseLabelValue(text);
  if (parsed.error) return parsed;
  const body = {name: cleanName, value: parsed.value, call_id: callId};
  if (comment && comment.trim()) body.comment = comment.trim();
  return {body};
}

export function labelText(label) {
  const v = label.value === true ? '✓ true' : label.value === false ? '✗ false' : String(label.value);
  return `${label.name}: ${v}${label.comment ? ` — ${label.comment}` : ''}`;
}

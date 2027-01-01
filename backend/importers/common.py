"""Shared helpers for turning local coding-agent logs into agent-tracer events."""
import json
import math
import re
import uuid
from datetime import datetime, timezone

PREVIEW_CHARS = 2000
ARGUMENT_CHARS = 4000
MAX_LINE_BYTES = 8 * 1024 * 1024
MAX_LINES = 200_000


_FRACTION = re.compile(r'(:\d{2})[.,](\d+)')
_COMPACT_OFFSET = re.compile(r'(\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)([+-]\d{2})(\d{2})$')


def parse_ts(value):
    """ISO 8601 to epoch seconds; None when missing or invalid.

    A timestamp with no offset is read as UTC, never as the importing machine's local time, so
    the same log gives the same times on every machine. ``Z``/``z``, ``±hhmm`` offsets and any
    number of fractional digits (cut to microseconds) are normalised first, so Python 3.10 and
    3.11+ read the same strings the same way.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text[-1] in 'Zz':
        text = text[:-1] + '+00:00'
    text = _FRACTION.sub(lambda m: f'{m.group(1)}.{m.group(2)[:6].ljust(6, "0")}', text, count=1)
    text = _COMPACT_OFFSET.sub(r'\1\2:\3', text)
    try:
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None or moment.utcoffset() is None:
            moment = moment.replace(tzinfo=timezone.utc)
        ts = moment.timestamp()
    except (ValueError, OverflowError):
        return None
    return ts if math.isfinite(ts) else None


def preview(value, limit=PREVIEW_CHARS):
    """A bounded text preview of any JSON value."""
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f'... [{len(text) - limit} more chars]'


def bounded(value, limit=ARGUMENT_CHARS):
    """Keep small JSON values intact; replace large ones with a preview string."""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return preview(str(value), limit)
    return value if len(text) <= limit else preview(text, limit)


def text_length(value):
    if value is None:
        return 0
    return len(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str))


def _reject_constant(name):
    raise ValueError(f'{name} is not valid JSON')


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f'{text} is out of range')
    return value


def read_jsonl(path):
    """Yield (line_number, object) for each JSON object line; count what was skipped."""
    skipped = 0
    with open(path, 'rb') as handle:
        for number, raw in enumerate(handle, 1):
            if number > MAX_LINES:
                skipped += 1
                break
            if len(raw) > MAX_LINE_BYTES or not raw.strip():
                skipped += bool(raw.strip())
                continue
            try:
                # NaN, Infinity and overflowing numbers are not JSON and cannot be stored, and a
                # line nested too deep for the decoder raises RecursionError: skip either line.
                obj = json.loads(raw, parse_constant=_reject_constant, parse_float=_finite_float)
            except (ValueError, RecursionError):
                skipped += 1
                continue
            if isinstance(obj, dict):
                yield number, obj
            else:
                skipped += 1
    if skipped:
        yield None, {'_skipped': skipped}


def stable_session_id(source, native_id):
    return uuid.uuid5(uuid.NAMESPACE_URL, f'agent-tracer:{source}:{native_id}').hex


class Timeline:
    """Collect events with timestamps, then number them in time order (file order breaks ties)."""

    def __init__(self):
        self.items = []

    def add(self, ts, kind, name, payload=None, *, call_id=None, parent_call_id=None, error=None):
        event = {'ts': ts, 'kind': kind, 'name': name, 'call_id': call_id,
                 'parent_call_id': parent_call_id, 'payload': payload or {}}
        if error is not None:
            event['error'] = error
        self.items.append(event)
        return event

    def events(self):
        known = [e['ts'] for e in self.items if e['ts'] is not None]
        fallback = min(known) if known else 0.0
        last = fallback
        for e in self.items:  # missing timestamps inherit the previous one
            if e['ts'] is None:
                e['ts'] = last
            last = e['ts']
        ordered = sorted(enumerate(self.items), key=lambda pair: (pair[1]['ts'], pair[0]))
        return [{'seq': seq, **event} for seq, (_, event) in enumerate(ordered, 1)]


def tool_error(message):
    return {'type': 'tool_error', 'message': preview(message, 500) or 'Tool reported a failure', 'retryable': None}

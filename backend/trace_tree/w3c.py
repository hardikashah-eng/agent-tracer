"""W3C Trace Context (`traceparent`) parsing and the span IDs agent-tracer gives recorded calls.

No network, no dependencies. Follows https://www.w3.org/TR/trace-context/ section 3.2:
`version-traceid-parentid-flags`, lower-case hex only, all-zero IDs and version `ff` invalid,
version `00` exactly 55 characters, later versions may append fields after a `-`.
"""
from __future__ import annotations

import hashlib
import re
from typing import NamedTuple

_HEADER = re.compile(r'([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})')
_TRACE_ID = re.compile(r'[0-9a-f]{32}')
_SPAN_ID = re.compile(r'[0-9a-f]{16}')

# Session metadata keys read by the trace tree. `traceparent` is the incoming header as received.
TRACEPARENT_KEY = 'traceparent'
AGENT_KEYS = ('agent', 'agent_name', 'service.name', 'name')
FRAMEWORK_KEYS = ('framework', 'source')


class TraceParent(NamedTuple):
    version: str
    trace_id: str
    parent_id: str
    flags: str

    @property
    def sampled(self) -> bool:
        return bool(int(self.flags, 16) & 1)


def parse_traceparent(value) -> TraceParent | None:
    """Return the parsed header, or None when it is missing or invalid (the spec says: ignore it)."""
    if not isinstance(value, str):
        return None
    value = value.strip(' \t')
    match = _HEADER.match(value)
    if not match:
        return None
    version, trace_id, parent_id, flags = match.groups()
    if version == 'ff' or not int(trace_id, 16) or not int(parent_id, 16):
        return None
    if version == '00' and len(value) != 55:
        return None
    if len(value) > 55 and value[55] != '-':
        return None
    return TraceParent(version, trace_id, parent_id, flags)


def format_traceparent(trace_id: str, span_id: str, sampled: bool = True) -> str:
    if not is_trace_id(trace_id) or not is_span_id(span_id):
        raise ValueError('trace_id must be 32 and span_id 16 lower-case hex characters, not all zero')
    return f'00-{trace_id}-{span_id}-{"01" if sampled else "00"}'


def is_trace_id(value) -> bool:
    return isinstance(value, str) and bool(_TRACE_ID.fullmatch(value)) and bool(int(value, 16))


def is_span_id(value) -> bool:
    return isinstance(value, str) and bool(_SPAN_ID.fullmatch(value)) and bool(int(value, 16))


def _digest(text: str, length: int) -> str:
    out = hashlib.sha256(text.encode('utf-8')).hexdigest()[:length]
    return out if int(out, 16) else '0' * (length - 1) + '1'


def session_trace(session_id: str, metadata: dict | None) -> tuple[str, str, str | None]:
    """Return (trace_id, source, parent_span_id) for a session.

    source is `traceparent` when the session recorded an incoming header, else `session-id`:
    a session ID that is already 32 hex characters (the tracer's own uuid4 IDs) is used as is,
    any other ID is hashed, so every session has a stable trace ID with no stored state.
    """
    header = parse_traceparent((metadata or {}).get(TRACEPARENT_KEY))
    if header:
        return header.trace_id, 'traceparent', header.parent_id
    sid = str(session_id)
    return (sid if is_trace_id(sid) else _digest('trace:' + sid, 32)), 'session-id', None


def call_span_id(session_id: str, call_id: str) -> str:
    """Span ID of a recorded call: the call ID itself when it already is one (OTLP imports),
    else a hash of session and call ID, so callers can compute it without asking the server."""
    call_id = str(call_id)
    return call_id if is_span_id(call_id) else _digest(f'span:{session_id}/{call_id}', 16)


def traceparent_for(session_id: str, call_id: str, metadata: dict | None = None, sampled: bool = True) -> str:
    """The `traceparent` header an agent sends on a handoff made inside call `call_id`.

    Pass the same metadata the session was created with, so a session that was itself called
    with a `traceparent` keeps its caller's trace ID.
    """
    trace_id, _, _ = session_trace(session_id, metadata)
    return format_traceparent(trace_id, call_span_id(session_id, call_id), sampled)


def child_metadata(traceparent: str | None, metadata: dict | None = None) -> dict:
    """Session metadata for an agent that was called with `traceparent` (e.g. an A2A server).

    Values become strings, as the external ingest API requires. An invalid or missing header
    is dropped, as the spec requires, so the session starts its own trace.
    """
    metadata = {str(k): str(v) for k, v in (metadata or {}).items() if v is not None}
    metadata.pop(TRACEPARENT_KEY, None)
    header = parse_traceparent(traceparent)
    if header:
        metadata[TRACEPARENT_KEY] = '-'.join(header[:4])
    return metadata

"""A standard OTLP/HTTP trace receiver (`POST /v1/traces`), framework-free so it can be tested alone.

Any OpenTelemetry SDK or Collector can point `OTEL_EXPORTER_OTLP_ENDPOINT` at Agent Tracer and
send `http/json` or `http/protobuf`, gzip or not. Spans are read by the same metadata-only
importer as `POST /api/external/otlp` (GenAI and OpenInference conventions). Exporters send one
trace over several batches, so a batch whose trace ID was seen before is merged into that
trace's session instead of opening a new one.
"""
import json
import zlib

from .otlp import MAX_BODY, parse_otlp_traces
from .otlp_proto import decode_trace_request, encode_status, encode_trace_response

JSON, PROTOBUF = 'json', 'protobuf'
MEDIA_TYPES = {'application/json': JSON, 'application/x-protobuf': PROTOBUF, 'application/protobuf': PROTOBUF}
SOURCE = 'otlp-http'
# google.rpc.Code values for the Status body of an error
INVALID_ARGUMENT, RESOURCE_EXHAUSTED, UNIMPLEMENTED = 3, 8, 12


class TooLarge(ValueError):
    """The batch, after decompression, is over MAX_BODY."""


class Unsupported(ValueError):
    """An encoding or content type this receiver does not read."""


def media_format(content_type):
    """Return JSON, PROTOBUF or None for a Content-Type header."""
    return MEDIA_TYPES.get((content_type or '').split(';', 1)[0].strip().lower())


def bearer_token(authorization):
    """The token of an `Authorization: Bearer <token>` header, for Collectors that send that form."""
    scheme, _, token = (authorization or '').partition(' ')
    return (token.strip() or None) if scheme.lower() == 'bearer' else None


def decompress(body, content_encoding):
    """Undo gzip, refusing anything that would decompress past MAX_BODY."""
    encoding = (content_encoding or 'identity').strip().lower()
    if encoding in ('', 'identity'):
        return bytes(body)
    if encoding != 'gzip':
        raise Unsupported(f'Unsupported Content-Encoding {encoding!r}')
    inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
    try:
        out = inflater.decompress(bytes(body), MAX_BODY + 1)
    except zlib.error as exc:
        raise ValueError('Invalid gzip body') from exc
    if len(out) > MAX_BODY:
        raise TooLarge('OTLP batch too large after decompression')
    if not inflater.eof or inflater.unused_data:
        raise ValueError('Truncated gzip body or trailing data')
    return out


def decode(body, fmt):
    """Return the batch as an OTLP/JSON dict."""
    if fmt == PROTOBUF:
        return decode_trace_request(body)
    return json.loads(body)


def read_batch(body, fmt, content_encoding=None):
    """Decompress, decode and parse one batch: (traces, skipped_spans). Raises ValueError on bad input."""
    try:
        return parse_otlp_traces(decode(decompress(body, content_encoding), fmt))
    except RecursionError as exc:
        raise ValueError('OTLP batch nested too deeply') from exc


def _phase(event):
    return 'start' if event['kind'].endswith('.before') else 'end'


def merge_events(old, new):
    """Merge a later batch's events into a trace's timeline.

    A span seen twice (an exporter retry) keeps its first copy, except that a real end replaces an
    `.incomplete` one. Events are re-sorted by time, starts first at equal times, and renumbered.
    """
    merged = {}
    for event in [*old, *new]:
        key = (event.get('call_id'), _phase(event))
        if key[0] is None:  # not from a span; keep as is
            key = (id(event), 'other')
        kept = merged.get(key)
        if kept is None or (kept['kind'].endswith('.incomplete') and not event['kind'].endswith('.incomplete')):
            merged[key] = event
    events = sorted(merged.values(), key=lambda e: (e['ts'], _phase(e) != 'start', e.get('seq', 0)))
    return [{**event, 'seq': i} for i, event in enumerate(events, 1)]


def success_body(fmt, skipped):
    """ExportTraceServiceResponse, with partial success when whole traces had nothing to import."""
    message = (f'{skipped} span(s) in traces with no GenAI or OpenInference span were not stored'
               if skipped else '')
    if fmt == PROTOBUF:
        return encode_trace_response(skipped, message), 'application/x-protobuf'
    body = {'partialSuccess': {'rejectedSpans': skipped, 'errorMessage': message}} if skipped else {}
    return json.dumps(body).encode(), 'application/json'


def error_body(fmt, code, message):
    """A google.rpc.Status body in the request's encoding; never echoes the batch."""
    if fmt == PROTOBUF:
        return encode_status(code, message), 'application/x-protobuf'
    return json.dumps({'code': code, 'message': message}).encode(), 'application/json'

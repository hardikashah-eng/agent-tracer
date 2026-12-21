"""Read OTLP/protobuf trace batches without a protobuf dependency; standard library only.

`decode_trace_request` turns an `ExportTraceServiceRequest` into the OTLP/JSON shape that
`backend.otlp.parse_otlp_traces` reads, so both encodings share one importer. It keeps only
what that importer uses: resource and span attributes with scalar values, IDs, timestamps and
the status code. Span names, span events, links, array, map and bytes attribute values are
skipped, because they can carry prompt or tool text.

Field numbers follow opentelemetry-proto (trace/v1/trace.proto, common/v1/common.proto,
collector/trace/v1/trace_service.proto). Unknown fields are skipped, as protobuf requires.
"""
import struct

from .otlp import MAX_SPANS

# Spans plus attributes one batch may decode into; bounds memory well below what 2 MiB of tiny items would build.
MAX_ITEMS = 262144
VARINT, FIXED64, LENGTH, FIXED32 = 0, 1, 2, 5


def _varint(data, pos):
    result = shift = 0
    while True:
        if pos >= len(data):
            raise ValueError('Truncated varint')
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift >= 70:
            raise ValueError('Varint too long')


def _fields(data):
    """Yield (field number, wire type, value) for one message; LENGTH values are bytes."""
    data = memoryview(data)
    pos = 0
    while pos < len(data):
        key, pos = _varint(data, pos)
        number, wire = key >> 3, key & 7
        if number == 0:
            raise ValueError('Invalid field number 0')
        if wire == VARINT:
            value, pos = _varint(data, pos)
        elif wire == FIXED64:
            if pos + 8 > len(data):
                raise ValueError('Truncated fixed64')
            value, pos = bytes(data[pos:pos + 8]), pos + 8
        elif wire == FIXED32:
            if pos + 4 > len(data):
                raise ValueError('Truncated fixed32')
            value, pos = bytes(data[pos:pos + 4]), pos + 4
        elif wire == LENGTH:
            size, pos = _varint(data, pos)
            if pos + size > len(data):
                raise ValueError('Truncated length-delimited field')
            value, pos = data[pos:pos + size], pos + size
        else:  # 3 and 4 are deprecated groups; 6 and 7 do not exist
            raise ValueError(f'Unsupported wire type {wire}')
        yield number, wire, value


def _expect(wire, wanted):
    if wire != wanted:
        raise ValueError('Unexpected wire type')


def _text(value):
    return bytes(value).decode('utf-8')  # UnicodeDecodeError is a ValueError


def _int64(raw):
    return raw - (1 << 64) if raw >= 1 << 63 else raw


def _any_value(data):
    """AnyValue; only string, bool, int and double survive, others become {} so the key is ignored."""
    out = {}
    for number, wire, value in _fields(data):
        if number == 1:
            _expect(wire, LENGTH)
            out = {'stringValue': _text(value)}
        elif number == 2:
            _expect(wire, VARINT)
            out = {'boolValue': bool(value)}
        elif number == 3:
            _expect(wire, VARINT)
            out = {'intValue': str(_int64(value))}  # proto3 JSON writes int64 as a string
        elif number == 4:
            _expect(wire, FIXED64)
            out = {'doubleValue': struct.unpack('<d', value)[0]}
        elif number in (5, 6, 7):  # array, key-value list, bytes: not read, may hold content
            out = {}
    return out


def _key_value(data):
    key, value = None, {}
    for number, wire, raw in _fields(data):
        if number == 1:
            _expect(wire, LENGTH)
            key = _text(raw)
        elif number == 2:
            _expect(wire, LENGTH)
            value = _any_value(raw)
    return {'key': key, 'value': value} if key is not None else None


class _Budget:
    def __init__(self):
        self.items = MAX_ITEMS
        self.spans = MAX_SPANS

    def take(self, items, span=False):
        self.items -= items
        self.spans -= span
        if self.items < 0:
            raise ValueError('Too many spans or attributes')
        if self.spans < 0:
            raise ValueError('Too many spans')


def _attributes(items, budget):
    budget.take(len(items))
    return [kv for kv in (_key_value(raw) for raw in items) if kv is not None]


def _status(data):
    code = 0
    for number, wire, value in _fields(data):
        if number == 3:
            _expect(wire, VARINT)
            code = value
    return {'code': code}


def _span(data, budget):
    budget.take(1, span=True)
    span, attrs = {}, []
    ids = {1: 'traceId', 2: 'spanId', 4: 'parentSpanId'}
    times = {7: 'startTimeUnixNano', 8: 'endTimeUnixNano'}
    for number, wire, value in _fields(data):
        if number in ids:
            _expect(wire, LENGTH)
            if len(value):
                span[ids[number]] = bytes(value).hex()
            else:
                span.pop(ids[number], None)
        elif number in times:
            _expect(wire, FIXED64)
            span[times[number]] = str(struct.unpack('<Q', value)[0])
        elif number == 9:
            _expect(wire, LENGTH)
            attrs.append(value)
        elif number == 15:
            _expect(wire, LENGTH)
            span['status'] = _status(value)
        # 3 trace_state, 5 name, 6 kind, 10-14 counts, events and links, 16 flags: not read
    span['attributes'] = _attributes(attrs, budget)
    return span


def _scope_spans(data, budget):
    spans = []
    for number, wire, value in _fields(data):
        if number == 2:
            _expect(wire, LENGTH)
            spans.append(_span(value, budget))
    return {'spans': spans}


def _resource(data, budget):
    attrs = []
    for number, wire, value in _fields(data):
        if number == 1:
            _expect(wire, LENGTH)
            attrs.append(value)
    return {'attributes': _attributes(attrs, budget)}


def _resource_spans(data, budget):
    out = {'scopeSpans': []}
    for number, wire, value in _fields(data):
        if number == 1:
            _expect(wire, LENGTH)
            out['resource'] = _resource(value, budget)
        elif number == 2:
            _expect(wire, LENGTH)
            out['scopeSpans'].append(_scope_spans(value, budget))
    return out


def decode_trace_request(data):
    """Decode an ExportTraceServiceRequest into the OTLP/JSON dict shape."""
    resource_spans, budget = [], _Budget()
    for number, wire, value in _fields(data):
        if number == 1:
            _expect(wire, LENGTH)
            resource_spans.append(_resource_spans(value, budget))
    return {'resourceSpans': resource_spans}


def _encode_varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _encode_field(number, wire, payload):
    key = _encode_varint(number << 3 | wire)
    if wire == LENGTH:
        return key + _encode_varint(len(payload)) + payload
    return key + payload


def encode_trace_response(rejected_spans=0, error_message=''):
    """ExportTraceServiceResponse; empty bytes when everything was accepted, as the spec asks."""
    partial = b''
    if rejected_spans:
        partial += _encode_field(1, VARINT, _encode_varint(rejected_spans))
    if error_message:
        partial += _encode_field(2, LENGTH, error_message.encode('utf-8'))
    return _encode_field(1, LENGTH, partial) if partial else b''


def encode_status(code, message):
    """google.rpc.Status, the body OTLP/HTTP returns with an error over protobuf."""
    return _encode_field(1, VARINT, _encode_varint(code)) + _encode_field(2, LENGTH, message.encode('utf-8'))

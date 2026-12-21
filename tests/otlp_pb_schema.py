"""An independent OTLP/protobuf encoder for tests, built from the real protobuf runtime.

The message layout is written out from opentelemetry-proto (trace/v1, common/v1, resource/v1,
collector/trace/v1) as a descriptor, so the receiver's hand-written decoder is checked against
Google's encoder rather than against itself. Returns None when protobuf is not installed.
"""
try:
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
except ImportError:  # pragma: no cover - protobuf is optional for the test suite
    descriptor_pb2 = None

F = None if descriptor_pb2 is None else descriptor_pb2.FieldDescriptorProto
PKG = 'agent_tracer_test.otlp'

# message name -> [(field name, number, type, label, message type name or None)]
LAYOUT = {
    'AnyValue': [('string_value', 1, 'STRING', 'OPTIONAL', None), ('bool_value', 2, 'BOOL', 'OPTIONAL', None),
                 ('int_value', 3, 'INT64', 'OPTIONAL', None), ('double_value', 4, 'DOUBLE', 'OPTIONAL', None),
                 ('array_value', 5, 'MESSAGE', 'OPTIONAL', 'ArrayValue'),
                 ('kvlist_value', 6, 'MESSAGE', 'OPTIONAL', 'KeyValueList'),
                 ('bytes_value', 7, 'BYTES', 'OPTIONAL', None)],
    'ArrayValue': [('values', 1, 'MESSAGE', 'REPEATED', 'AnyValue')],
    'KeyValueList': [('values', 1, 'MESSAGE', 'REPEATED', 'KeyValue')],
    'KeyValue': [('key', 1, 'STRING', 'OPTIONAL', None), ('value', 2, 'MESSAGE', 'OPTIONAL', 'AnyValue')],
    'Resource': [('attributes', 1, 'MESSAGE', 'REPEATED', 'KeyValue'),
                 ('dropped_attributes_count', 2, 'UINT32', 'OPTIONAL', None)],
    'InstrumentationScope': [('name', 1, 'STRING', 'OPTIONAL', None), ('version', 2, 'STRING', 'OPTIONAL', None)],
    'Status': [('message', 2, 'STRING', 'OPTIONAL', None), ('code', 3, 'INT32', 'OPTIONAL', None)],
    'Event': [('time_unix_nano', 1, 'FIXED64', 'OPTIONAL', None), ('name', 2, 'STRING', 'OPTIONAL', None),
              ('attributes', 3, 'MESSAGE', 'REPEATED', 'KeyValue')],
    'Span': [('trace_id', 1, 'BYTES', 'OPTIONAL', None), ('span_id', 2, 'BYTES', 'OPTIONAL', None),
             ('trace_state', 3, 'STRING', 'OPTIONAL', None), ('parent_span_id', 4, 'BYTES', 'OPTIONAL', None),
             ('name', 5, 'STRING', 'OPTIONAL', None), ('kind', 6, 'INT32', 'OPTIONAL', None),
             ('start_time_unix_nano', 7, 'FIXED64', 'OPTIONAL', None),
             ('end_time_unix_nano', 8, 'FIXED64', 'OPTIONAL', None),
             ('attributes', 9, 'MESSAGE', 'REPEATED', 'KeyValue'),
             ('events', 11, 'MESSAGE', 'REPEATED', 'Event'),
             ('status', 15, 'MESSAGE', 'OPTIONAL', 'Status'), ('flags', 16, 'FIXED32', 'OPTIONAL', None)],
    'ScopeSpans': [('scope', 1, 'MESSAGE', 'OPTIONAL', 'InstrumentationScope'),
                   ('spans', 2, 'MESSAGE', 'REPEATED', 'Span'), ('schema_url', 3, 'STRING', 'OPTIONAL', None)],
    'ResourceSpans': [('resource', 1, 'MESSAGE', 'OPTIONAL', 'Resource'),
                      ('scope_spans', 2, 'MESSAGE', 'REPEATED', 'ScopeSpans'),
                      ('schema_url', 3, 'STRING', 'OPTIONAL', None)],
    'ExportTraceServiceRequest': [('resource_spans', 1, 'MESSAGE', 'REPEATED', 'ResourceSpans')],
    'ExportTracePartialSuccess': [('rejected_spans', 1, 'INT64', 'OPTIONAL', None),
                                  ('error_message', 2, 'STRING', 'OPTIONAL', None)],
    'ExportTraceServiceResponse': [('partial_success', 1, 'MESSAGE', 'OPTIONAL', 'ExportTracePartialSuccess')],
    'RpcStatus': [('code', 1, 'INT32', 'OPTIONAL', None), ('message', 2, 'STRING', 'OPTIONAL', None)],
}


def _classes():
    if descriptor_pb2 is None:
        return None
    file = descriptor_pb2.FileDescriptorProto(name='agent_tracer_test_otlp.proto', package=PKG, syntax='proto3')
    for name, fields in LAYOUT.items():
        message = file.message_type.add(name=name)
        oneof = None
        if name == 'AnyValue':
            message.oneof_decl.add(name='value')
            oneof = 0
        for field_name, number, kind, label, type_name in fields:
            field = message.field.add(name=field_name, number=number, type=getattr(F, 'TYPE_' + kind),
                                      label=getattr(F, 'LABEL_' + label))
            if type_name:
                field.type_name = f'.{PKG}.{type_name}'
            if oneof is not None:
                field.oneof_index = oneof
    pool = descriptor_pool.DescriptorPool()
    pool.Add(file)
    return {name: message_factory.GetMessageClass(pool.FindMessageTypeByName(f'{PKG}.{name}')) for name in LAYOUT}


PB = _classes()


def _any(value, target):
    if isinstance(value, bool):
        target.bool_value = value
    elif isinstance(value, int):
        target.int_value = value
    elif isinstance(value, float):
        target.double_value = value
    elif isinstance(value, bytes):
        target.bytes_value = value
    elif isinstance(value, list):
        for item in value:
            _any(item, target.array_value.values.add())
    else:
        target.string_value = value


def _attributes(attributes, target):
    for key, value in attributes.items():
        kv = target.add(key=key)
        _any(value, kv.value)


def encode_request(resources):
    """resources: [{'attributes': {...}, 'spans': [span spec]}]; a span spec has hex IDs, int nanos,
    an attribute dict, an optional status code and optional name/events, as an SDK would send."""
    request = PB['ExportTraceServiceRequest']()
    for resource in resources:
        rs = request.resource_spans.add()
        _attributes(resource.get('attributes', {}), rs.resource.attributes)
        scope = rs.scope_spans.add()
        scope.scope.name = 'test-instrumentor'
        for spec in resource['spans']:
            span = scope.spans.add(trace_id=bytes.fromhex(spec['trace_id']), span_id=bytes.fromhex(spec['span_id']),
                                   name=spec.get('name', ''), kind=3, start_time_unix_nano=spec['start'])
            if spec.get('parent'):
                span.parent_span_id = bytes.fromhex(spec['parent'])
            if spec.get('end'):
                span.end_time_unix_nano = spec['end']
            _attributes(spec.get('attributes', {}), span.attributes)
            for name in spec.get('events', []):
                event = span.events.add(time_unix_nano=spec['start'], name=name)
                _attributes({'exception.message': name}, event.attributes)
            if spec.get('status'):
                span.status.code = spec['status']
                span.status.message = 'status message'
    return request.SerializeToString()


def to_json(resources):
    """The same batch in OTLP/JSON, for comparing the two encodings."""
    def value(v):
        if isinstance(v, bool):
            return {'boolValue': v}
        if isinstance(v, int):
            return {'intValue': str(v)}
        if isinstance(v, float):
            return {'doubleValue': v}
        if isinstance(v, list):
            return {'arrayValue': {'values': [value(x) for x in v]}}
        return {'stringValue': v}

    def attrs(d):
        return [{'key': k, 'value': value(v)} for k, v in d.items()]

    out = []
    for resource in resources:
        spans = []
        for spec in resource['spans']:
            span = {'traceId': spec['trace_id'], 'spanId': spec['span_id'], 'name': spec.get('name', ''),
                    'startTimeUnixNano': str(spec['start']), 'attributes': attrs(spec.get('attributes', {}))}
            if spec.get('parent'):
                span['parentSpanId'] = spec['parent']
            if spec.get('end'):
                span['endTimeUnixNano'] = str(spec['end'])
            if spec.get('status'):
                span['status'] = {'code': spec['status'], 'message': 'status message'}
            spans.append(span)
        out.append({'resource': {'attributes': attrs(resource.get('attributes', {}))},
                    'scopeSpans': [{'scope': {'name': 'test-instrumentor'}, 'spans': spans}]})
    return {'resourceSpans': out}

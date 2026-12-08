"""Metadata-only importer for OTLP/JSON GenAI traces; no network or tool execution."""
import re


MAX_BODY = 2 * 1024 * 1024
MAX_SPANS = 4096
GEN_AI_KINDS = {
    'execute_tool': 'tool',
    'invoke_agent': 'agent',
    'create_agent': 'agent',
    'chat': 'llm',
    'generate_content': 'llm',
    'text_completion': 'llm',
    'embeddings': 'llm',
}


def _objects(value):
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise ValueError('Expected OTLP object arrays')
    return value


def _attributes(span):
    return {attr['key']: attr.get('value') for attr in _objects(span.get('attributes', []))
            if isinstance(attr.get('key'), str) and isinstance(attr.get('value'), dict)}


def _id(span, key, length, required=True):
    value = span.get(key)
    if not value and not required:
        return None
    if not isinstance(value, str) or not re.fullmatch(f'[0-9a-fA-F]{{{length}}}', value) or not int(value, 16):
        raise ValueError(f'Invalid {key}')
    return value.lower()


def _ns(value):
    if type(value) is int:
        n = value
    elif isinstance(value, str) and re.fullmatch(r'[0-9]{1,20}', value):
        n = int(value)
    else:
        return None
    return n if 0 < n < 1 << 64 else None


def _text(attrs, key):
    value = attrs.get(key, {}).get('stringValue')
    return value[:128] if isinstance(value, str) and value.strip() else None


def parse_otlp(document):
    """Return separate, ordered timeline records per trace, keyed by span identity."""
    if not isinstance(document, dict):
        raise ValueError('Expected an OTLP/JSON object')
    groups = {}
    total = 0
    for resource_index, resource in enumerate(_objects(document.get('resourceSpans'))):
        for scope in _objects(resource.get('scopeSpans', [])):
            for span in _objects(scope.get('spans', [])):
                total += 1
                if total > MAX_SPANS:
                    raise ValueError('Too many spans')
                tid, sid = _id(span, 'traceId', 32), _id(span, 'spanId', 16)
                parent = _id(span, 'parentSpanId', 16, required=False)
                group = groups.setdefault(tid, {})
                if sid in group:
                    raise ValueError('Duplicate span ID')
                attrs = _attributes(span)
                op = _text(attrs, 'gen_ai.operation.name')
                # Do not use span.name as a fallback: it may contain raw user text.
                name = _text(attrs, {'tool': 'gen_ai.tool.name', 'agent': 'gen_ai.agent.name',
                                     'llm': 'gen_ai.request.model'}.get(GEN_AI_KINDS.get(op))) or op
                group[sid] = (parent, GEN_AI_KINDS.get(op), name, span, attrs, resource_index)

    results = []
    for group in groups.values():
        visited = set()
        for sid in group:
            chain = set()
            while sid in group and sid not in visited:
                if sid in chain:
                    raise ValueError('Cyclic span parent links')
                chain.add(sid)
                sid = group[sid][0]
            visited.update(chain)
        ordered = []
        for sid, (parent, kind, name, span, attrs, resource_index) in group.items():
            if kind is None:
                continue
            start = _ns(span.get('startTimeUnixNano'))
            if start is None:
                raise ValueError('GenAI span is missing a valid start timestamp')
            end = _ns(span.get('endTimeUnixNano'))
            while parent in group and group[parent][1] is None:
                parent = group[parent][0]
            if end is not None and end < start:
                raise ValueError('Span ended before it started')
            payload = {'call_id': sid, 'parent_call_id': parent, 'source': 'otlp-genai'}
            if step_id := _text(attrs, 'agent_tracer.step_id'):
                payload['step_id'] = step_id
            status = span.get('status')
            error = isinstance(status, dict) and status.get('code') in (2, 'STATUS_CODE_ERROR')
            clock_domain = f'otlp-resource:{resource_index}'
            ordered.append((start, 0, f'{kind}.before', name, payload, clock_domain, start))
            suffix = 'incomplete' if end is None else 'error' if error else 'after'
            ordered.append((end or start, 1, f'{kind}.{suffix}', name,
                            payload, clock_domain, end))
        if ordered:
            ordered.sort(key=lambda item: item[:2])
            events = [dict(seq=i, ts=ts / 1e9, kind=kind, name=name, call_id=payload['call_id'],
                           clock_domain=domain, source_time_ns=str(raw_ns) if raw_ns is not None else None,
                           parent_call_id=payload['parent_call_id'], payload=payload)
                      for i, (ts, _, kind, name, payload, domain, raw_ns) in enumerate(ordered, 1)]
            results.append(events)
    if not results:
        raise ValueError('No supported GenAI spans')
    return results

"""Metadata-only importer for OTLP/JSON GenAI and OpenInference traces; no network or tool execution.

Two span conventions are read: OpenTelemetry GenAI (`gen_ai.operation.name`) and
OpenInference (`openinference.span.kind`, used by Arize Phoenix and its instrumentors).
Only names, identifiers, timing, status and token counts are kept; message content is not.
"""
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
# OpenInference span kinds; CHAIN, PROMPT and UNKNOWN are structural and collapse into their parent.
OPENINFERENCE_KINDS = {
    'LLM': 'llm',
    'EMBEDDING': 'llm',
    'TOOL': 'tool',
    'RETRIEVER': 'tool',
    'RERANKER': 'tool',
    'GUARDRAIL': 'tool',
    'EVALUATOR': 'tool',
    'AGENT': 'agent',
}
NAME_KEYS = {
    'gen_ai': {'tool': 'gen_ai.tool.name', 'agent': 'gen_ai.agent.name', 'llm': 'gen_ai.request.model'},
    'openinference': {'tool': 'tool.name', 'agent': 'agent.name', 'llm': 'llm.model_name'},
}
# (usage field, attribute keys in preference order); cached and reasoning counts are subsets.
USAGE_KEYS = (
    ('input_tokens', ('gen_ai.usage.input_tokens', 'llm.token_count.prompt')),
    ('output_tokens', ('gen_ai.usage.output_tokens', 'llm.token_count.completion')),
    ('total_tokens', ('llm.token_count.total',)),
    ('cached_tokens', ('gen_ai.usage.cache_read.input_tokens', 'llm.token_count.prompt_details.cache_read')),
    ('cache_creation_input_tokens', ('gen_ai.usage.cache_creation.input_tokens', 'llm.token_count.prompt_details.cache_write')),
    ('reasoning_tokens', ('gen_ai.usage.reasoning.output_tokens', 'llm.token_count.completion_details.reasoning')),
)
MAX_TOKENS = 10**12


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


def _count(attrs, key):
    value = attrs.get(key, {})
    raw = value.get('intValue', value.get('doubleValue'))
    if isinstance(raw, str) and re.fullmatch(r'[0-9]{1,13}', raw):
        raw = int(raw)
    if type(raw) is float and raw.is_integer():
        raw = int(raw)
    return raw if type(raw) is int and 0 <= raw < MAX_TOKENS else None


def _usage(attrs):
    usage = {}
    for field, keys in USAGE_KEYS:
        count = next((c for c in (_count(attrs, key) for key in keys) if c is not None), None)
        if count is not None:
            usage[field] = count
    if 'cached_tokens' in usage:  # the flame chart reads cached_tokens, the Harness Advisor cache_read_input_tokens
        usage['cache_read_input_tokens'] = usage['cached_tokens']
    return usage


def _timeline_order(ordered):
    """Sort (ts, phase, kind, name, payload) records in place into the order the steps happened.

    Timestamps decide first. At one timestamp, spans that ran for a while finish first (children before
    parents), then spans start (parents before children), then spans that took no time or never finished
    close (children before parents). Without this a tool would start before the model call that asked for
    it finished, and a child before its parent. Records still tied keep the batch's order.
    """
    parent = {payload['call_id']: payload['parent_call_id'] for _, phase, _, _, payload in ordered if phase == 'start'}

    def ancestors(cid):
        cid = parent.get(cid)
        while cid in parent:
            yield cid
            cid = parent[cid]

    depth = {cid: sum(1 for _ in ancestors(cid)) for cid in parent}
    # A span that ends when one of its descendants starts closes after it, like a span that took no time.
    open_at = {(ancestor, ts) for ts, phase, _, _, payload in ordered if phase == 'start'
               for ancestor in ancestors(payload['call_id'])}

    def key(item):
        ts, phase, _, _, payload = item
        cid = payload['call_id']
        if phase == 'start':
            return ts, 1, depth[cid]
        return ts, 0 if phase == 'end' and (cid, ts) not in open_at else 2, -depth[cid]

    ordered.sort(key=key)


def _classify(attrs):
    """Return (convention, agent-tracer kind or None, label) for a span."""
    if op := _text(attrs, 'gen_ai.operation.name'):
        return 'gen_ai', GEN_AI_KINDS.get(op), op
    if oi := _text(attrs, 'openinference.span.kind'):
        oi = oi.upper()
        return 'openinference', OPENINFERENCE_KINDS.get(oi), oi.lower()
    return None, None, None


def parse_otlp(document):
    """Return separate, ordered timeline records per trace, keyed by span identity."""
    if not isinstance(document, dict):
        raise ValueError('Expected an OTLP/JSON object')
    groups = {}
    total = 0
    for resource in _objects(document.get('resourceSpans')):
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
                convention, kind, label = _classify(attrs)
                # Do not use span.name as a fallback: it may contain raw user text.
                name = (_text(attrs, NAME_KEYS[convention].get(kind)) if kind else None) or label
                if convention == 'gen_ai' and kind == 'llm' and not _text(attrs, 'gen_ai.request.model'):
                    name = _text(attrs, 'gen_ai.response.model') or name
                group[sid] = (parent, kind, name, span, attrs, convention)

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
        for sid, (parent, kind, name, span, attrs, convention) in group.items():
            if kind is None:
                continue
            start = _ns(span.get('startTimeUnixNano'))
            if start is None:
                raise ValueError('GenAI span is missing a valid start timestamp')
            end = _ns(span.get('endTimeUnixNano'))
            if end is not None and end < start:
                raise ValueError('Span ended before it started')
            while parent in group and group[parent][1] is None:
                parent = group[parent][0]
            payload = {'call_id': sid, 'parent_call_id': parent,
                       'source': 'openinference' if convention == 'openinference' else 'otlp-genai'}
            if step_id := _text(attrs, 'agent_tracer.step_id'):
                payload['step_id'] = step_id
            if convention == 'openinference' and kind == 'tool' and label != 'tool':
                payload['span_kind'] = label
            status = span.get('status')
            error = isinstance(status, dict) and status.get('code') in (2, 'STATUS_CODE_ERROR')
            ordered.append((start, 'start', f'{kind}.before', name, payload))
            suffix = 'incomplete' if end is None else 'error' if error else 'after'
            end_payload = dict(payload)
            if kind == 'llm' and (usage := _usage(attrs)):
                end_payload['usage'] = usage
            ordered.append((end or start, 'end' if end and end > start else 'instant', f'{kind}.{suffix}', name, end_payload))
        if ordered:
            _timeline_order(ordered)
            events = [dict(seq=i, ts=ts / 1e9, kind=kind, name=name, call_id=payload['call_id'],
                           parent_call_id=payload['parent_call_id'], payload=payload)
                      for i, (ts, _, kind, name, payload) in enumerate(ordered, 1)]
            results.append(events)
    if not results:
        raise ValueError('No supported GenAI or OpenInference spans')
    return results

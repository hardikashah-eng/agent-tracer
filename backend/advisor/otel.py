"""Convert OTLP/JSON spans (GenAI, MCP and OpenInference conventions) into tracer-style events.

Only attributes needed by the advisor are read. The conventions are still in
Development status upstream, so several aliases are accepted.
"""
from __future__ import annotations

import json
from typing import Any


def _attr_value(v: dict) -> Any:
    for key in ('stringValue', 'intValue', 'doubleValue', 'boolValue'):
        if key in v:
            val = v[key]
            return int(val) if key == 'intValue' else val
    if 'arrayValue' in v:
        return [_attr_value(x) for x in v['arrayValue'].get('values', [])]
    return None


def _attrs(span: dict) -> dict:
    raw = span.get('attributes', {})
    if isinstance(raw, dict):
        return raw
    return {a['key']: _attr_value(a.get('value', {})) for a in raw if 'key' in a}


def _maybe_json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


CONVERSATION_KEYS = ('gen_ai.conversation.id', 'session.id')


def _conversation(attrs: dict):
    return next((attrs[k] for k in CONVERSATION_KEYS if attrs.get(k)), None)


def _key(value):
    return str(value) if value not in (None, '') else None


def _with_trace_conversations(spans) -> list[dict]:
    """Give spans without a conversation id the conversation their trace belongs to.

    Instrumentations often set gen_ai.conversation.id on some spans only (say the agent or chat span but
    not its tool calls), which would split one trace into a conversation session and a traceId session.
    A span with no id takes its nearest ancestor's id; failing that, the trace's id when every span that
    carries one agrees. A trace that spans several conversations keeps unclaimed spans under its traceId,
    and spans with no traceId are left alone.
    Spans are copied, never changed in place.
    """
    spans = list(spans)
    by_id: dict[tuple, dict] = {}
    per_trace: dict[str | None, set] = {}
    for span in spans:
        trace = _key(span.get('traceId'))
        if _key(span.get('spanId')):
            by_id[(trace, _key(span.get('spanId')))] = span
        conv = _conversation(_attrs(span))
        if conv:
            per_trace.setdefault(trace, set()).add(str(conv))
    out = []
    for span in spans:
        a = _attrs(span)
        trace = _key(span.get('traceId'))
        if trace is None or _conversation(a) or not per_trace.get(trace):
            out.append(span)
            continue
        conv, seen, parent = None, set(), _key(span.get('parentSpanId'))
        while parent and parent not in seen and (trace, parent) in by_id:
            seen.add(parent)
            ancestor = by_id[(trace, parent)]
            conv = _conversation(_attrs(ancestor))
            if conv:
                break
            parent = _key(ancestor.get('parentSpanId'))
        if not conv and len(per_trace[trace]) == 1:
            conv = next(iter(per_trace[trace]))
        out.append({**span, 'attributes': {**a, 'gen_ai.conversation.id': conv}} if conv else span)
    return out


def _first(attrs: dict, *keys):
    return next((attrs[k] for k in keys if attrs.get(k) is not None), None)


def iter_spans(export: dict):
    for rs in export.get('resourceSpans', []):
        for ss in rs.get('scopeSpans', rs.get('instrumentationLibrarySpans', [])):
            yield from ss.get('spans', [])


def spans_to_sessions(export: dict) -> list[dict]:
    """Group spans by trace (or gen_ai.conversation.id) and emit before/after events per span."""
    sessions: dict[str, list] = {}
    for span in _with_trace_conversations(iter_spans(export)):
        a = _attrs(span)
        sid = str(a.get('gen_ai.conversation.id') or a.get('session.id') or span.get('traceId', 'trace'))
        start = int(span.get('startTimeUnixNano', 0)) / 1e9
        end = int(span.get('endTimeUnixNano', 0)) / 1e9 or start
        op = a.get('gen_ai.operation.name')
        oi_kind = str(a.get('openinference.span.kind') or '').upper()
        name = span.get('name', '')
        tool = a.get('gen_ai.tool.name') or a.get('mcp.tool.name') or (a.get('tool.name') if oi_kind == 'TOOL' else None)
        if not tool and name.startswith('tools/call '):
            tool = name.split(' ', 1)[1]
        failed = (span.get('status', {}).get('code') in (2, 'STATUS_CODE_ERROR')) or bool(a.get('error.type'))
        if tool and (op in (None, 'execute_tool') or a.get('mcp.method.name') == 'tools/call'):
            server = a.get('mcp.server.name') or a.get('server.address') or 'unknown'
            arguments = _first(a, 'gen_ai.tool.call.arguments', *(('input.value',) if oi_kind == 'TOOL' else ()))
            before = {'arguments': _maybe_json(arguments if arguments is not None else {}) or {},
                      'transport': 'mcp' if a.get('mcp.method.name') or name.startswith('tools/call') else a.get('tool.transport', 'unknown'),
                      'server': server}
            result = _first(a, 'gen_ai.tool.call.result', *(('output.value',) if oi_kind == 'TOOL' else ()))
            after = {'result': _maybe_json(result),
                     'duration_ms': (end - start) * 1000}
            if a.get('tool.upstream_ms') is not None:
                after['upstream_ms'] = a['tool.upstream_ms']
            if failed:
                after['error'] = a.get('error.type') or span.get('status', {}).get('message') or 'error'
                after['error_type'] = a.get('error.type')
            events = sessions.setdefault(sid, [])
            cid = span.get('spanId')
            events.append({'ts': start, 'kind': 'tool.before', 'name': tool, 'call_id': cid, 'payload': before})
            events.append({'ts': end, 'kind': 'tool.error' if failed else 'tool.after', 'name': tool, 'call_id': cid, 'payload': after})
        elif (op in ('chat', 'text_completion', 'generate_content') or a.get('gen_ai.usage.input_tokens') is not None
              or oi_kind == 'LLM'):
            model = (a.get('gen_ai.request.model') or a.get('gen_ai.response.model') or a.get('llm.model_name')
                     or name or 'model')
            usage = {'input_tokens': _first(a, 'gen_ai.usage.input_tokens', 'llm.token_count.prompt'),
                     'output_tokens': _first(a, 'gen_ai.usage.output_tokens', 'llm.token_count.completion'),
                     'cache_read_input_tokens': _first(a, 'gen_ai.usage.cache_read.input_tokens',
                                                       'gen_ai.usage.cache_read_input_tokens',
                                                       'llm.token_count.prompt_details.cache_read')}
            events = sessions.setdefault(sid, [])
            cid = span.get('spanId')
            events.append({'ts': start, 'kind': 'llm.before', 'name': model, 'call_id': cid, 'payload': {}})
            events.append({'ts': end, 'kind': 'llm.after', 'name': model, 'call_id': cid,
                           'payload': {'usage': usage, 'duration_ms': (end - start) * 1000,
                                       'output': _maybe_json(a.get('gen_ai.output.messages', a.get('output.value')))}})
    result = []
    for sid, events in sessions.items():
        events.sort(key=lambda e: (e['ts'], 0 if e['kind'].endswith('before') else 1))
        for i, e in enumerate(events, 1):
            e['seq'] = i
        result.append({'id': sid, 'events': events, 'metadata': {'source': 'otel'}})
    return result

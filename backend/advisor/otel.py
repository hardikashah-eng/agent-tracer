"""Convert OTLP/JSON spans (GenAI, MCP and OpenInference conventions) into tracer-style events.

Only attributes needed by the advisor are read. The conventions are still in
Development status upstream, so several aliases are accepted.
"""
from __future__ import annotations

import json
import re
from typing import Any


def _int(value) -> int | None:
    """OTLP/JSON 64-bit integers: a JSON number or a decimal string; null or anything else is missing."""
    if type(value) is int:
        return value
    if type(value) is float and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r'\s*-?[0-9]{1,20}\s*', value):
        return int(value)
    return None


def _attr_value(v: dict) -> Any:
    for key in ('stringValue', 'intValue', 'doubleValue', 'boolValue'):
        if key in v:
            val = v[key]
            return _int(val) if key == 'intValue' else val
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


def _first(attrs: dict, *keys):
    return next((attrs[k] for k in keys if attrs.get(k) is not None), None)


def iter_spans(export: dict):
    for rs in export.get('resourceSpans', []):
        for ss in rs.get('scopeSpans', rs.get('instrumentationLibrarySpans', [])):
            yield from ss.get('spans', [])


def _emit(keyed: list, start: float, end: float, before: dict, after: dict) -> None:
    """Queue a span's start and end events with keys that order ties at the same timestamp.

    At one instant, spans that started earlier end first (rank 0), then spans start (rank 1), then
    zero-length spans end (rank 2), so a call that starts exactly when another ends is not placed inside it.
    Among starts the longer span opens first; among ends the later-started span closes first; arrival
    order breaks any remaining tie.
    """
    n = len(keyed)
    keyed.append(((start, 1, -end, n), before))
    keyed.append(((end, 0 if end > start else 2, -start, n), after))


def spans_to_sessions(export: dict) -> list[dict]:
    """Group spans by trace (or gen_ai.conversation.id) and emit before/after events per span."""
    sessions: dict[str, list] = {}
    for span in iter_spans(export):
        a = _attrs(span)
        sid = str(a.get('gen_ai.conversation.id') or a.get('session.id') or span.get('traceId', 'trace'))
        start_ns = _int(span.get('startTimeUnixNano'))
        end_ns = _int(span.get('endTimeUnixNano'))
        # A missing (absent, null or malformed) timestamp falls back to the other one, so the span
        # gets zero duration rather than a crash or a duration measured from the Unix epoch.
        start = (start_ns if start_ns else end_ns or 0) / 1e9
        end = (end_ns or 0) / 1e9 or start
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
            cid = span.get('spanId')
            _emit(sessions.setdefault(sid, []), start, end,
                  {'ts': start, 'kind': 'tool.before', 'name': tool, 'call_id': cid, 'payload': before},
                  {'ts': end, 'kind': 'tool.error' if failed else 'tool.after', 'name': tool, 'call_id': cid, 'payload': after})
        elif (op in ('chat', 'text_completion', 'generate_content') or a.get('gen_ai.usage.input_tokens') is not None
              or oi_kind == 'LLM'):
            model = (a.get('gen_ai.request.model') or a.get('gen_ai.response.model') or a.get('llm.model_name')
                     or name or 'model')
            usage = {'input_tokens': _first(a, 'gen_ai.usage.input_tokens', 'llm.token_count.prompt'),
                     'output_tokens': _first(a, 'gen_ai.usage.output_tokens', 'llm.token_count.completion'),
                     'cache_read_input_tokens': _first(a, 'gen_ai.usage.cache_read.input_tokens',
                                                       'gen_ai.usage.cache_read_input_tokens',
                                                       'llm.token_count.prompt_details.cache_read')}
            cid = span.get('spanId')
            _emit(sessions.setdefault(sid, []), start, end,
                  {'ts': start, 'kind': 'llm.before', 'name': model, 'call_id': cid, 'payload': {}},
                  {'ts': end, 'kind': 'llm.after', 'name': model, 'call_id': cid,
                   'payload': {'usage': usage, 'duration_ms': (end - start) * 1000,
                               'output': _maybe_json(a.get('gen_ai.output.messages', a.get('output.value')))}})
    result = []
    for sid, keyed in sessions.items():
        keyed.sort(key=lambda item: item[0])
        events = [e for _, e in keyed]
        for i, e in enumerate(events, 1):
            e['seq'] = i
        result.append({'id': sid, 'events': events, 'metadata': {'source': 'otel'}})
    return result

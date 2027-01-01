"""Export captured sessions as OTLP/JSON traces using the OpenTelemetry GenAI conventions.

Each session becomes one trace: a root ``invoke_agent`` span, a ``chat {model}`` span per
model call and an ``execute_tool {tool}`` span per tool call, nested by ``parent_call_id``.
Token usage, models, tool names, call IDs, step IDs and errors become attributes; other events
(context snapshots, debug pauses...) become span events carrying only their kind, name and seq.

Prompt and tool content is **not** exported unless ``include_content`` is set, because
other tools and colleagues will read the file. With it, the opt-in GenAI attributes
(``gen_ai.input.messages``, ``gen_ai.output.messages``, ``gen_ai.tool.call.arguments``,
``gen_ai.tool.call.result``) are filled with JSON cut to ``max_content_chars``.

The output loads into any OTLP backend (Jaeger, Grafana Tempo, Arize Phoenix, Langfuse,
an OpenTelemetry Collector) and back into Agent Tracer through ``POST /api/external/otlp``.
``--endpoint`` posts it to an OTLP/HTTP JSON receiver such as ``http://localhost:4318/v1/traces``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SCOPE = {'name': 'agent-tracer.export', 'version': '1.0.0'}
SPAN_KIND_INTERNAL, SPAN_KIND_CLIENT = 1, 3
STATUS_UNSET, STATUS_OK, STATUS_ERROR = 0, 1, 2
COMPLETIONS = ('after', 'error', 'failed', 'incomplete')
MAX_SPANS = 4000  # below the importer's 4096 limit, so an export always loads back


def _hex(seed: str, length: int) -> str:
    value = hashlib.sha256(seed.encode('utf-8')).hexdigest()[:length]
    return value if int(value, 16) else '1'.rjust(length, '0')


def _ns(ts) -> str | None:
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and math.isfinite(ts) and ts > 0:
        return str(int(round(ts * 1e9)))
    return None


def _attr(key, value):
    if isinstance(value, bool):
        v = {'boolValue': value}
    elif isinstance(value, int):
        v = {'intValue': str(value)}
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None
        v = {'doubleValue': value}
    elif isinstance(value, str):
        v = {'stringValue': value}
    elif isinstance(value, (list, tuple)) and all(isinstance(x, str) for x in value):
        v = {'arrayValue': {'values': [{'stringValue': x} for x in value]}}
    else:
        return None
    return {'key': key, 'value': v}


def _attrs(pairs: dict) -> list:
    return [a for k, v in pairs.items() if v is not None and (a := _attr(k, v)) is not None]


def _num(*values):
    for v in values:
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0:
            return int(v) if float(v).is_integer() else v
    return None


def _usage(payload: dict) -> dict:
    u = payload.get('usage') if isinstance(payload.get('usage'), dict) else payload.get('tokens')
    u = u if isinstance(u, dict) else {}
    details = u.get('input_tokens_details') or u.get('prompt_tokens_details') or {}
    out_details = u.get('output_tokens_details') or u.get('completion_tokens_details') or {}
    details = details if isinstance(details, dict) else {}
    out_details = out_details if isinstance(out_details, dict) else {}
    return {
        'gen_ai.usage.input_tokens': _num(u.get('input'), u.get('input_tokens'), u.get('prompt_tokens')),
        'gen_ai.usage.output_tokens': _num(u.get('output'), u.get('output_tokens'), u.get('completion_tokens')),
        'gen_ai.usage.cache_read.input_tokens': _num(u.get('cached'), u.get('cached_input'),
                                                     u.get('cache_read_input_tokens'), details.get('cached_tokens')),
        # Anthropic prompt-cache writes; the importers, auto-instrumentation and OTLP import keep them
        'gen_ai.usage.cache_creation.input_tokens': _num(u.get('cache_creation_input_tokens'),
                                                         u.get('cache_write_input_tokens'), u.get('cache_write')),
        'gen_ai.usage.reasoning.output_tokens': _num(u.get('reasoning'), u.get('reasoning_tokens'),
                                                     out_details.get('reasoning_tokens')),
    }


def _content(value, limit):
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f'... [{len(text) - limit} more chars]'


def _failed(event, payload) -> bool:
    return (event.get('kind', '').endswith(('.error', '.failed')) or bool(payload.get('error') or payload.get('exception'))
            or payload.get('success') is False or payload.get('status') in ('error', 'failed'))


def _error_message(event, payload) -> str:
    if isinstance(event.get('error'), dict) and event['error'].get('message'):
        return str(event['error']['message'])[:500]
    return str(payload.get('error') or payload.get('exception') or 'Failure reported')[:500]


def _pair(events):
    """Start and completion events per call, matched by call_id then by name order."""
    calls, by_id, by_name = [], {}, {}
    for e in events:
        family, _, suffix = str(e.get('kind', '')).partition('.')
        if family not in ('llm', 'tool'):
            continue
        key = (family, e.get('name'))
        if suffix == 'before':
            call = {'family': family, 'start': e, 'end': None}
            calls.append(call)
            if e.get('call_id'):
                by_id[(family, e['call_id'])] = call
            by_name.setdefault(key, []).append(call)
        elif suffix in COMPLETIONS:
            call = by_id.pop((family, e.get('call_id')), None) if e.get('call_id') else None
            queue = by_name.get(key, [])
            if call is None:
                call = next((c for c in queue if c['end'] is None and not c['start'].get('call_id')), None)
            if call is None:
                call = {'family': family, 'start': None, 'end': e}
                calls.append(call)
            else:
                call['end'] = e
                if call in queue:
                    queue.remove(call)
    return calls


def _parent_span(calls, calls_of_id, parent_call, i, root_id) -> str:
    """Span ID of the call a parent_call_id names: the latest earlier call with that ID, never the call itself."""
    candidates = [j for j in calls_of_id.get(parent_call, ()) if j != i]
    if not candidates:
        return root_id
    earlier = [j for j in candidates if j < i]
    return calls[earlier[-1] if earlier else candidates[0]]['span_id']


def session_to_otlp(session: dict, *, include_content=False, max_content_chars=4000) -> dict:
    """One session body ({id, status, events, metadata}) as an OTLP/JSON ExportTraceServiceRequest."""
    events = [e for e in session.get('events') or [] if isinstance(e, dict)]
    sid = str(session.get('id') or 'session')
    metadata = session.get('metadata') or {}
    trace_id = _hex('trace:' + sid, 32)
    stamps = [e['ts'] for e in events if _ns(e.get('ts'))]
    fallback = session.get('recorded_at') if _ns(session.get('recorded_at')) else time.time()
    first, last = (min(stamps), max(stamps)) if stamps else (fallback, fallback)
    root_id = _hex(f'root:{sid}', 16)
    start_event = next((e for e in events if e.get('kind') == 'agent.start'), None)
    agent_name = (start_event or {}).get('name') or str(metadata.get('agent') or 'agent')
    status = session.get('status') or 'unknown'
    failed = status == 'failed' or any(e.get('kind') in ('agent.failed', 'agent.error') for e in events)
    goal = ((start_event or {}).get('payload') or {}).get('goal')
    root_attrs = {'gen_ai.operation.name': 'invoke_agent', 'gen_ai.agent.name': agent_name,
                  'gen_ai.conversation.id': sid, 'agent_tracer.session_id': sid, 'agent_tracer.status': status}
    if include_content and goal is not None:
        root_attrs['agent_tracer.goal'] = _content(goal, max_content_chars)
    root = {'traceId': trace_id, 'spanId': root_id, 'name': f'invoke_agent {agent_name}',
            'kind': SPAN_KIND_INTERNAL, 'startTimeUnixNano': _ns(first), 'endTimeUnixNano': _ns(last),
            'attributes': _attrs(root_attrs), 'events': [],
            'status': {'code': STATUS_ERROR, 'message': 'agent run failed'} if failed
            else {'code': STATUS_OK} if status == 'completed' else {'code': STATUS_UNSET}}
    spans, used, calls_of_id = [], {root_id}, {}
    calls = _pair(events)[:MAX_SPANS - 1]
    for i, call in enumerate(calls):
        anchor = call['start'] or call['end']
        cid = anchor.get('call_id') or f"{call['family']}-{anchor.get('seq', i)}"
        # One span ID per call, not per call ID: a call ID may be reused once its call has ended, and an
        # llm and a tool call may share one. The OTLP data model needs span IDs unique within a trace.
        span_id, salt = _hex(f'span:{sid}:{call["family"]}:{cid}:{i}', 16), 0
        while span_id in used:
            salt += 1
            span_id = _hex(f'span:{sid}:{call["family"]}:{cid}:{i}:{salt}', 16)
        used.add(span_id)
        call['cid'], call['span_id'] = cid, span_id
        calls_of_id.setdefault(cid, []).append(i)
    for i, call in enumerate(calls):
        start, end = call['start'], call['end']
        anchor = start or end
        sp, ep = (start or {}).get('payload') or {}, (end or {}).get('payload') or {}
        name = str(anchor.get('name') or call['family'])
        parent_call = anchor.get('parent_call_id') or sp.get('parent_call_id')
        attrs = {'agent_tracer.call_id': call['cid'], 'agent_tracer.seq': anchor.get('seq'),
                 'agent_tracer.step_id': sp.get('step_id') or ep.get('step_id')}
        if call['family'] == 'llm':
            model = ep.get('response_model') or ep.get('model') or sp.get('model') or name
            attrs.update({'gen_ai.operation.name': 'chat', 'gen_ai.request.model': sp.get('model') or name,
                          'gen_ai.response.model': model, 'gen_ai.provider.name': sp.get('provider') or ep.get('provider'),
                          'agent_tracer.cost_usd': _num(ep.get('cost_usd')), **_usage(ep)})
            span_name, kind = f'chat {name}', SPAN_KIND_CLIENT
            if include_content:
                attrs['gen_ai.input.messages'] = _content(sp.get('messages') or sp.get('input'), max_content_chars)
                attrs['gen_ai.output.messages'] = _content(ep.get('response') or ep.get('output') or ep.get('messages'),
                                                           max_content_chars)
        else:
            attrs.update({'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': name,
                          'gen_ai.tool.call.id': call['cid'], 'agent_tracer.cost_usd': _num(ep.get('cost_usd'))})
            span_name, kind = f'execute_tool {name}', SPAN_KIND_INTERNAL
            if include_content:
                attrs['gen_ai.tool.call.arguments'] = _content(sp.get('arguments'), max_content_chars)
                attrs['gen_ai.tool.call.result'] = _content(ep.get('result'), max_content_chars)
        span_status = {'code': STATUS_UNSET}
        incomplete = end is None or str(end.get('kind', '')).endswith('.incomplete')
        if end is not None and _failed(end, ep):
            span_status = {'code': STATUS_ERROR, 'message': _error_message(end, ep)}
            attrs['error.type'] = str(ep.get('error_type') or (end.get('error') or {}).get('type') or 'error')[:128]
        if incomplete:
            attrs['agent_tracer.incomplete'] = True
        t0 = _ns((start or end).get('ts')) or _ns(first)
        span = {'traceId': trace_id, 'spanId': call['span_id'],
                'parentSpanId': _parent_span(calls, calls_of_id, parent_call, i, root_id), 'name': span_name, 'kind': kind,
                'startTimeUnixNano': t0, 'attributes': _attrs(attrs), 'events': [], 'status': span_status}
        if not incomplete:
            span['endTimeUnixNano'] = _ns(end.get('ts')) or t0
        spans.append(span)
    # Remaining events become metadata-only span events on the call open at that moment, or the root.
    call_seqs = {id(c['start']) for c in calls if c['start']} | {id(c['end']) for c in calls if c['end']}
    windows = [(int(s['startTimeUnixNano'] or 0), int(s.get('endTimeUnixNano') or s['startTimeUnixNano'] or 0), s)
               for s in spans]
    for e in events:
        if id(e) in call_seqs or not _ns(e.get('ts')):
            continue
        t = int(_ns(e['ts']))
        holder = min((w for w in windows if w[0] <= t <= w[1]), key=lambda w: w[1] - w[0], default=(0, 0, root))[2]
        holder['events'].append({'timeUnixNano': str(t), 'name': str(e.get('kind')),
                                 'attributes': _attrs({'agent_tracer.seq': e.get('seq'),
                                                       'agent_tracer.name': e.get('name')})})
    resource = _attrs({'service.name': str(metadata.get('service') or 'agent-tracer'),
                       'agent_tracer.session_id': sid})
    return {'resourceSpans': [{'resource': {'attributes': resource},
                               'scopeSpans': [{'scope': SCOPE, 'spans': [root, *spans]}]}]}


def sessions_to_otlp(sessions, **options) -> dict:
    merged = []
    for s in sessions:
        merged.extend(session_to_otlp(s, **options)['resourceSpans'])
    return {'resourceSpans': merged}


def post(document: dict, endpoint: str, headers: dict | None = None, timeout=10.0) -> int:
    """POST OTLP/JSON to an OTLP/HTTP receiver; returns the HTTP status or raises OSError."""
    if not endpoint.startswith(('http://', 'https://')):
        raise ValueError('endpoint must be an http(s) URL, e.g. http://localhost:4318/v1/traces')
    request = urllib.request.Request(endpoint, data=json.dumps(document).encode('utf-8'), method='POST',
                                     headers={'Content-Type': 'application/json', **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - user-chosen URL
        return response.status


_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def parse_headers(values) -> dict:
    """Turn repeated ``--header NAME=VALUE`` arguments into a dict.

    Raises ValueError for an argument with no ``=`` or with a name that is not a valid
    HTTP header name (a curl-style ``Name: value`` lands here), instead of dropping it and
    sending the export without, say, its Authorization header. The message names the
    argument by position only, so a token in it is never echoed to the terminal.
    """
    headers = {}
    for number, value in enumerate(values, 1):
        name, sep, text = value.partition('=')
        if not sep or not _HEADER_NAME.fullmatch(name):
            raise ValueError(f'--header #{number} is not NAME=VALUE with a valid header name '
                             f'(write e.g. --header "Authorization=Bearer $TOKEN", not "Authorization: ...")')
        headers[name] = text
    return headers


def _default_db():
    if os.environ.get('AGENT_TRACER_DB'):
        return os.environ['AGENT_TRACER_DB']
    for candidate in (Path('data/agent-tracer.sqlite3'), Path.home() / '.agent-tracer' / 'agent-tracer.sqlite3'):
        if candidate.exists():
            return str(candidate)
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.otlp_export',
                                     description='Export Agent Tracer sessions as OTLP/JSON GenAI traces.')
    parser.add_argument('--db', help='SQLite trace store (default: AGENT_TRACER_DB or the usual locations)')
    parser.add_argument('--session', action='append', default=[], help='Session ID to export (repeatable)')
    parser.add_argument('--all', action='store_true', help='Export every captured session')
    parser.add_argument('--include-content', action='store_true',
                        help='Also export prompts, responses, tool arguments and results (cut to --max-content-chars)')
    parser.add_argument('--max-content-chars', type=int, default=4000)
    parser.add_argument('-o', '--output', help='Write OTLP/JSON here (default: stdout)')
    parser.add_argument('--endpoint', help='POST to an OTLP/HTTP JSON receiver, e.g. http://localhost:4318/v1/traces')
    parser.add_argument('--header', action='append', default=[], metavar='NAME=VALUE',
                        help='Extra HTTP header for --endpoint (repeatable)')
    args = parser.parse_args(argv)
    if not args.session and not args.all:
        parser.error('pass --session ID (repeatable) or --all')
    db = args.db or _default_db()
    if not db:
        parser.error('no trace database: pass --db or set AGENT_TRACER_DB')
    from .storage import SQLiteStore
    store = SQLiteStore(db)
    try:
        bodies = [b for b in store.load() if not (b.get('metadata') or {}).get('analysis')]
    finally:
        store.close()
    if args.session:
        wanted = set(args.session)
        bodies = [b for b in bodies if b.get('id') in wanted]
        missing = wanted - {b.get('id') for b in bodies}
        if missing:
            parser.error('unknown session: ' + ', '.join(sorted(missing)))
    document = sessions_to_otlp(bodies, include_content=args.include_content,
                                max_content_chars=max(0, args.max_content_chars))
    spans = sum(len(s['spans']) for r in document['resourceSpans'] for s in r['scopeSpans'])
    if args.endpoint:
        try:
            headers = parse_headers(args.header)
        except ValueError as exc:
            parser.error(str(exc))
        try:
            status = post(document, args.endpoint, headers)
        except (OSError, ValueError, urllib.error.URLError) as exc:
            print(f'error: export to {args.endpoint} failed: {exc}', file=sys.stderr)
            return 1
        print(f'Sent {len(bodies)} sessions ({spans} spans) to {args.endpoint}: HTTP {status}', file=sys.stderr)
    text = json.dumps(document, indent=2)
    if args.output:
        if not _write_output(Path(args.output), text):
            return 2
        print(f'Wrote {len(bodies)} sessions ({spans} spans) to {args.output}', file=sys.stderr)
    elif not args.endpoint:
        sys.stdout.write(text + '\n')
    return 0


def _write_output(path: Path, text: str) -> bool:
    """Write -o, creating missing parent directories; report an OSError instead of raising it."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    except OSError as exc:
        print(f'error: cannot write OTLP/JSON to {path}: {exc}', file=sys.stderr)
        return False
    return True


if __name__ == '__main__':
    raise SystemExit(main())

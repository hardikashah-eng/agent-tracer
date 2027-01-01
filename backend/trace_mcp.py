"""Read-only stdio MCP server that lets a coding agent query its own traces.

    {"mcpServers": {"agent-tracer": {"command": "python3", "args": ["-m", "backend.trace_mcp"],
                                     "env": {"PYTHONPATH": "/path/to/agent-tracer",
                                             "AGENT_TRACER_DB": "/path/to/agent-tracer.sqlite3"}}}}

Claude Code: ``claude mcp add agent-tracer -- python3 -m backend.trace_mcp --db <path>``
(run from the repository root, or set PYTHONPATH).

Tools: list_sessions, get_session, get_events, search_events, find_errors, diagnose_session,
compare_sessions. The database is opened read-only (``mode=ro``) on every call, so a running
server sees new events and can never change a trace. Answers are bounded: payloads are cut to
``max_payload_chars`` and every answer to ``MAX_TEXT`` characters, so a large trace does not fill
the agent's context. Standard library only.
"""
from __future__ import annotations

import argparse
import copy
import fnmatch
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

from .overview import metadata_text
from .comparison import compare
from .diagnosis import diagnose

PROTOCOL = '2025-06-18'
MAX_TEXT = 40_000
DEFAULT_PAYLOAD_CHARS = 1_500
FAILED_SUFFIXES = ('.error', '.failed')


class ToolError(Exception):
    pass


def _int(args, key, default, low, high):
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f'{key} must be an integer')
    return max(low, min(high, value))


def _str(args, key, default=None):
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ToolError(f'{key} must be a string')
    return value


TOOLS = [
    {'name': 'list_sessions', 'description': 'List captured agent sessions, newest first, with status, duration, call '
     'counts and error count. Filter by status (completed, failed, interrupted, running...) or by a text that must '
     'appear in the session metadata.',
     'inputSchema': {'type': 'object', 'properties': {
         'status': {'type': 'string'}, 'metadata_contains': {'type': 'string'},
         'limit': {'type': 'integer', 'default': 20, 'minimum': 1, 'maximum': 200}}}},
    {'name': 'get_session', 'description': 'Overview of one session: status, goal, duration, event counts by kind, '
     'the tools and models called, and every error with its sequence number. Start here, then use get_events.',
     'inputSchema': {'type': 'object', 'properties': {'session_id': {'type': 'string'}}, 'required': ['session_id']}},
    {'name': 'get_events', 'description': 'Events of one session in order. Filter by kind and name with shell globs '
     '(e.g. kind="tool.*", name="search*") and page with from_seq. Payloads are cut to max_payload_chars.',
     'inputSchema': {'type': 'object', 'properties': {
         'session_id': {'type': 'string'}, 'kind': {'type': 'string', 'default': '*'},
         'name': {'type': 'string', 'default': '*'}, 'from_seq': {'type': 'integer', 'default': 1},
         'limit': {'type': 'integer', 'default': 50, 'minimum': 1, 'maximum': 500},
         'max_payload_chars': {'type': 'integer', 'default': DEFAULT_PAYLOAD_CHARS, 'minimum': 0, 'maximum': 20000}},
         'required': ['session_id']}},
    {'name': 'search_events', 'description': 'Case-insensitive text search in event names and payloads, in one session '
     'or across all sessions. Returns matching events with a short excerpt around the match.',
     'inputSchema': {'type': 'object', 'properties': {
         'query': {'type': 'string'}, 'session_id': {'type': 'string'},
         'limit': {'type': 'integer', 'default': 20, 'minimum': 1, 'maximum': 200}}, 'required': ['query']}},
    {'name': 'find_errors', 'description': 'Failed tool, model and agent events across recent sessions (or one '
     'session), newest session first, with the error message and the event that preceded each failure.',
     'inputSchema': {'type': 'object', 'properties': {
         'session_id': {'type': 'string'}, 'limit': {'type': 'integer', 'default': 20, 'minimum': 1, 'maximum': 200}}}},
    {'name': 'diagnose_session', 'description': 'Run the local root-cause rules on one session: ranked hypotheses with '
     'observations, evidence sequence numbers and next checks. Heuristic, not proof.',
     'inputSchema': {'type': 'object', 'properties': {'session_id': {'type': 'string'}}, 'required': ['session_id']}},
    {'name': 'compare_sessions', 'description': 'Align two sessions step by step and list where they differ, starting '
     'with the first divergence. Use it to compare a failing run with a passing one.',
     'inputSchema': {'type': 'object', 'properties': {
         'baseline': {'type': 'string'}, 'candidate': {'type': 'string'},
         'limit': {'type': 'integer', 'default': 20, 'minimum': 1, 'maximum': 200},
         'max_payload_chars': {'type': 'integer', 'default': 600, 'minimum': 0, 'maximum': 20000}},
         'required': ['baseline', 'candidate']}},
]


def default_db() -> str | None:
    if os.environ.get('AGENT_TRACER_DB'):
        return os.environ['AGENT_TRACER_DB']
    for candidate in (Path('data/agent-tracer.sqlite3'), Path.home() / '.agent-tracer' / 'agent-tracer.sqlite3'):
        if candidate.exists():
            return str(candidate)
    return None


class TraceReader:
    """Reads session bodies written by SQLiteStore without ever writing to the file."""

    def __init__(self, path: str | None):
        self.path = path

    def load(self) -> list[dict]:
        if not self.path or self.path == ':memory:':
            raise ToolError('No trace database: pass --db or set AGENT_TRACER_DB')
        if not Path(self.path).exists():
            raise ToolError(f'Trace database not found: {self.path}')
        uri = Path(self.path).resolve().as_uri() + '?mode=ro'
        try:
            db = sqlite3.connect(uri, uri=True)
            try:
                rows = db.execute('SELECT body FROM sessions ORDER BY rowid').fetchall()
            finally:
                db.close()
        except sqlite3.Error as exc:
            raise ToolError(f'Cannot read trace database: {exc}') from exc
        bodies = []
        for (body,) in rows:
            try:
                item = json.loads(body)
            except ValueError:
                continue
            if isinstance(item, dict) and not (item.get('metadata') or {}).get('analysis'):
                bodies.append(item)
        return bodies

    def get(self, session_id) -> dict:
        if not isinstance(session_id, str) or not session_id:
            raise ToolError('session_id is required')
        bodies = self.load()
        exact = [b for b in bodies if b.get('id') == session_id]
        prefix = [b for b in bodies if str(b.get('id', '')).startswith(session_id)]
        found = exact or prefix
        if len(found) != 1:
            raise ToolError(f'No session {session_id}' if not found else f'Session prefix {session_id} is ambiguous')
        return found[0]


def _failed(event) -> bool:
    p = event.get('payload') or {}
    return (event.get('kind', '').endswith(FAILED_SUFFIXES) or bool(p.get('error') or p.get('exception'))
            or p.get('success') is False or p.get('status') in ('error', 'failed'))


def _error_text(event) -> str:
    if isinstance(event.get('error'), dict):
        return str(event['error'].get('message', ''))[:300]
    p = event.get('payload') or {}
    return str(p.get('error') or p.get('exception') or p.get('status') or 'failure reported')[:300]


def _times(events):
    stamps = [e['ts'] for e in events if isinstance(e.get('ts'), (int, float))]
    return (min(stamps), max(stamps)) if stamps else (None, None)


def _summary(body) -> dict:
    events = body.get('events') or []
    start, end = _times(events)
    return {'id': body.get('id'), 'status': body.get('status'), 'events': len(events),
            'started_at': start, 'duration_s': round(end - start, 3) if start is not None else None,
            'llm_calls': sum(e.get('kind') == 'llm.before' for e in events),
            'tool_calls': sum(e.get('kind') == 'tool.before' for e in events),
            'errors': sum(_failed(e) for e in events), 'metadata': body.get('metadata') or {}}


def _cut(value, limit):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return text[:limit] + f'... [{len(text) - limit} more chars]'


def _event(e, limit):
    out = {k: e.get(k) for k in ('seq', 'ts', 'kind', 'name', 'call_id', 'parent_call_id')}
    out['payload'] = _cut(e.get('payload') or {}, limit)
    if e.get('error'):
        out['error'] = e['error']
    return out


def _newest_first(bodies):
    return sorted(bodies, key=lambda b: _times(b.get('events') or [])[0] or 0, reverse=True)


def list_sessions(reader, args):
    limit = _int(args, 'limit', 20, 1, 200)
    status, needle = _str(args, 'status'), _str(args, 'metadata_contains')
    rows = []
    for body in _newest_first(reader.load()):
        if status and body.get('status') != status:
            continue
        if needle and needle.lower() not in metadata_text(body.get('metadata') or {}).lower():
            continue
        rows.append(_summary(body))
    shown = rows[:limit]
    return {'summary': f'{len(rows)} matching sessions; showing {len(shown)}.', 'sessions': shown}


def get_session(reader, args):
    body = reader.get(args.get('session_id'))
    events = body.get('events') or []
    kinds, tools, models = {}, {}, {}
    for e in events:
        kinds[e.get('kind')] = kinds.get(e.get('kind'), 0) + 1
        if e.get('kind') == 'tool.before':
            tools[e.get('name')] = tools.get(e.get('name'), 0) + 1
        if e.get('kind') == 'llm.before':
            models[e.get('name')] = models.get(e.get('name'), 0) + 1
    goal = next(((e.get('payload') or {}).get('goal') or (e.get('payload') or {}).get('task')
                 for e in events if e.get('kind') == 'agent.start'), None)
    errors = [{'seq': e.get('seq'), 'kind': e.get('kind'), 'name': e.get('name'), 'message': _error_text(e)}
              for e in events if _failed(e)]
    info = _summary(body)
    text = (f"Session {info['id']} is {info['status']}: {info['events']} events, {info['llm_calls']} model calls, "
            f"{info['tool_calls']} tool calls, {len(errors)} errors.")
    if errors:
        text += f" First error at seq {errors[0]['seq']} ({errors[0]['name']}): {errors[0]['message'][:120]}"
    return {'summary': text, **info, 'goal': _cut(goal, 500) if goal is not None else None,
            'event_kinds': kinds, 'tools': tools, 'models': models, 'error_events': errors[:50],
            'last_event': _event(events[-1], 300) if events else None}


def get_events(reader, args):
    body = reader.get(args.get('session_id'))
    kind, name = _str(args, 'kind') or '*', _str(args, 'name') or '*'
    start = _int(args, 'from_seq', 1, 0, 10**12)
    limit = _int(args, 'limit', 50, 1, 500)
    chars = _int(args, 'max_payload_chars', DEFAULT_PAYLOAD_CHARS, 0, 20000)
    matched = [e for e in body.get('events') or [] if (e.get('seq') or 0) >= start
               and fnmatch.fnmatch(str(e.get('kind')), kind) and fnmatch.fnmatch(str(e.get('name')), name)]
    page = matched[:limit]
    next_seq = matched[limit]['seq'] if len(matched) > limit else None
    text = f'{len(page)} of {len(matched)} matching events from seq {start}.'
    if next_seq is not None:
        text += f' More from seq {next_seq}.'
    return {'summary': text, 'session_id': body.get('id'), 'next_from_seq': next_seq,
            'events': [_event(e, chars) for e in page]}


def search_events(reader, args):
    query = _str(args, 'query')
    if not query or not query.strip():
        raise ToolError('query is required')
    needle = query.lower()
    limit = _int(args, 'limit', 20, 1, 200)
    session_id = _str(args, 'session_id')
    bodies = [reader.get(session_id)] if session_id else _newest_first(reader.load())
    hits, total = [], 0
    for body in bodies:
        for e in body.get('events') or []:
            text = f"{e.get('name')} " + json.dumps(e.get('payload') or {}, ensure_ascii=False, default=str)
            at = text.lower().find(needle)
            if at < 0:
                continue
            total += 1
            if len(hits) < limit:
                lo = max(0, at - 80)
                hits.append({'session_id': body.get('id'), 'seq': e.get('seq'), 'kind': e.get('kind'),
                             'name': e.get('name'), 'excerpt': ('...' if lo else '') + text[lo:at + len(query) + 80]})
    return {'summary': f'{total} matching events; showing {len(hits)}.', 'matches': hits}


def find_errors(reader, args):
    limit = _int(args, 'limit', 20, 1, 200)
    session_id = _str(args, 'session_id')
    bodies = [reader.get(session_id)] if session_id else _newest_first(reader.load())
    found = []
    for body in bodies:
        events = body.get('events') or []
        for i, e in enumerate(events):
            if not _failed(e):
                continue
            before = events[i - 1] if i else None
            found.append({'session_id': body.get('id'), 'seq': e.get('seq'), 'kind': e.get('kind'),
                          'name': e.get('name'), 'message': _error_text(e),
                          'preceded_by': before and {'seq': before.get('seq'), 'kind': before.get('kind'),
                                                     'name': before.get('name')}})
    by_name = {}
    for f in found:
        by_name[f['name']] = by_name.get(f['name'], 0) + 1
    common = ', '.join(f'{n} ({c})' for n, c in sorted(by_name.items(), key=lambda x: -x[1])[:5])
    text = f'{len(found)} failed events' + (f'; most frequent: {common}.' if found else '.')
    return {'summary': text, 'errors': found[:limit]}


def diagnose_session(reader, args):
    body = reader.get(args.get('session_id'))
    report = diagnose(copy.deepcopy(body.get('events') or []), body.get('status', 'unknown'), False)
    hypotheses = report.get('hypotheses') or []
    text = report.get('summary', '')
    if hypotheses:
        text += f" Top: {hypotheses[0]['title']} (evidence seq {hypotheses[0]['evidence_seqs']})."
    return {'session_id': body.get('id'), **report, 'summary': text}


def compare_sessions(reader, args):
    a, b = reader.get(args.get('baseline')), reader.get(args.get('candidate'))
    limit = _int(args, 'limit', 20, 1, 200)
    chars = _int(args, 'max_payload_chars', 600, 0, 20000)
    as_obj = lambda body: SimpleNamespace(id=body.get('id'), events=body.get('events') or [],
                                          metadata=body.get('metadata') or {})
    report = compare(as_obj(a), as_obj(b))
    slim = lambda d: {**{k: v for k, v in d.items() if k not in ('baseline', 'candidate')},
                      'baseline': d['baseline'] and _event(d['baseline'], chars),
                      'candidate': d['candidate'] and _event(d['candidate'], chars)}
    diffs = report['differences']
    first = diffs[0] if diffs else None
    text = (f'{len(diffs)} differing steps; first divergence at step {first["step"]} ({first["type"]}).'
            if first else 'No differences in aligned steps.')
    return {'summary': text, 'baseline_id': report['baseline_id'], 'candidate_id': report['candidate_id'],
            'differences': [slim(d) for d in diffs[:limit]], 'differences_total': len(diffs),
            'metadata_differences': report['metadata_differences'], 'alignment': report['alignment'],
            'warning': report['warning']}


HANDLERS = {'list_sessions': list_sessions, 'get_session': get_session, 'get_events': get_events,
            'search_events': search_events, 'find_errors': find_errors, 'diagnose_session': diagnose_session,
            'compare_sessions': compare_sessions}


def call_tool(reader: TraceReader, name: str, args: dict) -> dict:
    handler = HANDLERS.get(name)
    if handler is None:
        raise ToolError(f'Unknown tool {name}')
    if not isinstance(args, dict):
        raise ToolError('arguments must be an object')
    return handler(reader, args)


def _render(out: dict) -> str:
    body = json.dumps({k: v for k, v in out.items() if k != 'summary'}, ensure_ascii=False, default=str)
    text = out['summary'] + '\n\n' + body
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f'\n... [answer cut at {MAX_TEXT} characters; narrow the query or lower limit]'
    return text


def handle(message: dict, reader: TraceReader) -> dict | None:
    if not isinstance(message, dict):
        return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid request'}}
    method, mid = message.get('method'), message.get('id')
    if mid is None:
        return None  # notification
    if message.get('params') is not None and not isinstance(message['params'], dict):
        return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32602, 'message': 'params must be an object'}}
    if method == 'initialize':
        version = (message.get('params') or {}).get('protocolVersion') or PROTOCOL
        return {'jsonrpc': '2.0', 'id': mid, 'result': {
            'protocolVersion': version, 'capabilities': {'tools': {}},
            'serverInfo': {'name': 'agent-tracer', 'version': '1.0.0'},
            'instructions': 'Read-only access to Agent Tracer sessions. Start with list_sessions or find_errors, '
                            'then get_session and get_events for detail.'}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        params = message.get('params') or {}
        try:
            text, is_error = _render(call_tool(reader, params.get('name'), params.get('arguments') or {})), False
        except ToolError as exc:
            text, is_error = str(exc), True
        except Exception as exc:  # a bad trace or argument must not stop the server for the rest of the session
            text, is_error = f'Internal error in {params.get("name")}: {type(exc).__name__}: {exc}', True
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'content': [{'type': 'text', 'text': text}], 'isError': is_error}}
    return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': f'Method not found: {method}'}}


def serve(reader: TraceReader, stdin=sys.stdin, stdout=sys.stdout) -> int:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}}
        else:
            try:
                reply = handle(message, reader)
            except Exception as exc:  # keep serving the next request
                mid = message.get('id') if isinstance(message, dict) else None
                reply = {'jsonrpc': '2.0', 'id': mid,
                         'error': {'code': -32603, 'message': f'Internal error: {type(exc).__name__}: {exc}'}}
        if reply is not None:
            stdout.write(json.dumps(reply, default=str) + '\n')
            stdout.flush()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.trace_mcp',
                                     description='Read-only MCP server over Agent Tracer sessions (stdio).')
    parser.add_argument('--db', help='SQLite trace store (default: AGENT_TRACER_DB or the usual locations)')
    parser.add_argument('--call', metavar='TOOL', help='Call one tool and print its answer, then exit (for testing)')
    parser.add_argument('--args', default='{}', help='JSON arguments for --call')
    args = parser.parse_args(argv)
    reader = TraceReader(args.db or default_db())
    if args.call:
        try:
            print(_render(call_tool(reader, args.call, json.loads(args.args))))
        except (ToolError, ValueError) as exc:
            print(f'error: {exc}', file=sys.stderr)
            return 2
        return 0
    return serve(reader)


if __name__ == '__main__':
    raise SystemExit(main())

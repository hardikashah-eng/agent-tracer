"""CLI: python -m backend.trace_tree [FILES ...] [--db PATH] [--trace ID | --session ID] [--all] [--json]

Prints recorded runs that crossed agents as one tree. Reads session JSON files ({id, events,
metadata} objects or lists of them) and/or an agent-tracer SQLite database; read-only.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from .tree import build_traces, render_text


def _read(args):
    sessions = []
    for path in args.inputs:
        obj = json.loads(Path(path).read_text(encoding='utf-8'))
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            if isinstance(item, dict):
                item.setdefault('id', Path(path).stem)
                sessions.append(item)
    db = args.db or (None if args.inputs else os.environ.get('AGENT_TRACER_DB', 'data/agent-tracer.sqlite3'))
    if db:
        if db != ':memory:' and not Path(db).exists():
            raise FileNotFoundError(f'No database at {db}')
        from ..storage import SQLiteStore
        store = SQLiteStore(db)
        try:
            sessions.extend(b for b in store.load() if not (b.get('metadata') or {}).get('analysis'))
        finally:
            store.close()
    return sessions


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m backend.trace_tree',
                                     description='Show runs that crossed agents and frameworks as one trace tree.')
    parser.add_argument('inputs', nargs='*', help='session JSON files (default: the agent-tracer database)')
    parser.add_argument('--db', help='agent-tracer SQLite database (default: $AGENT_TRACER_DB when no files are given)')
    pick = parser.add_mutually_exclusive_group()
    pick.add_argument('--trace', help='show only this 32-hex trace ID')
    pick.add_argument('--session', help='show only the trace that holds this session ID')
    parser.add_argument('--all', action='store_true', help='also show single-session traces')
    parser.add_argument('--json', action='store_true', help='print JSON instead of text')
    args = parser.parse_args(argv)
    try:
        sessions = _read(args)
    except (OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    traces = build_traces(sessions)
    if args.trace:
        traces = [t for t in traces if t['trace_id'] == args.trace.lower()]
    elif args.session:
        traces = [t for t in traces if args.session in t['sessions']]
    elif not args.all:
        traces = [t for t in traces if t['multi_agent']]
    if args.json:
        print(json.dumps(traces, indent=2))
        return 0
    if not traces:
        wanted = 'that trace' if args.trace else 'that session' if args.session else 'any run that crossed agents'
        print(f'No recorded trace matches {wanted}. Sessions join one tree when the called agent records the '
              'incoming traceparent header in its metadata (see docs/TRACE_TREE.md).', file=sys.stderr)
        return 1
    print('\n\n'.join(render_text(t) for t in traces))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

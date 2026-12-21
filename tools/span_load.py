"""Write one large synthetic session into a trace store and time the writes and the reload.

Used for the TRC-08 validation (docs/POSTGRES.md): a 100,000-span session must load in the UI.

    python tools/span_load.py --db postgresql://tracer@localhost/traces --spans 100000
    python tools/span_load.py --db /tmp/big.sqlite3 --spans 20000 --live 200

Each span is a tool.before/tool.after pair (two events) under a few root calls, so the UI's
span tree has real nesting. ``--live N`` also appends N more spans one event at a time, the
way a running agent does, and reports the per-save latency. The session ends completed, so
the server shows it as finished after a restart. Point the server at the same --db and open
the session to check the UI.
"""
import argparse
import os
import statistics
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.storage import describe_target, open_store  # noqa: E402


def span_events(start_seq, count, t0, roots=10):
    events = []
    seq = start_seq
    for i in range(count):
        call_id = f'call-{start_seq + i:07d}'
        parent = None if i % 1000 == 0 else f'call-{start_seq + (i // 1000) * 1000:07d}'
        name = ('search', 'read_file', 'llm', 'write_file')[i % 4]
        family = 'llm' if name == 'llm' else 'tool'
        ts = t0 + seq * 0.001
        events.append({'seq': seq + 1, 'ts': ts, 'kind': f'{family}.before', 'name': name, 'call_id': call_id,
                       'parent_call_id': parent, 'payload': {'call_id': call_id, 'args': {'i': i, 'root': i % roots}}})
        events.append({'seq': seq + 2, 'ts': ts + 0.0005, 'kind': f'{family}.after', 'name': name, 'call_id': call_id,
                       'parent_call_id': parent, 'payload': {'call_id': call_id, 'result': f'ok {i}',
                                                             'usage': {'input_tokens': 120, 'output_tokens': 30}}})
        seq += 2
    return events


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--db', default=os.environ.get('AGENT_TRACER_DB'), help='SQLite path or postgresql:// URL')
    parser.add_argument('--spans', type=int, default=100_000, help='spans written in one batch (default 100000)')
    parser.add_argument('--live', type=int, default=0, help='spans then appended one event at a time')
    args = parser.parse_args(argv)
    if not args.db:
        parser.error('pass --db or set AGENT_TRACER_DB')
    t0 = time.time()
    events = span_events(0, args.spans, t0)
    session = SimpleNamespace(id=uuid.uuid4().hex, status='running', events=events, breakpoints=[], seq=len(events),
                              state={}, metadata={'source': 'span_load', 'spans': str(args.spans)}, recorded_at=t0)
    store = open_store(args.db)
    try:
        started = time.perf_counter()
        store.save(session)
        print(f'wrote {args.spans} spans ({len(events)} events) to {describe_target(args.db)} '
              f'in {time.perf_counter() - started:.2f}s')
        latencies = []
        for event in span_events(len(session.events), args.live, t0):
            session.events.append(event)
            session.seq = len(session.events)
            started = time.perf_counter()
            store.save(session)
            latencies.append(time.perf_counter() - started)
        if latencies:
            latencies.sort()
            print(f'appended {args.live} spans ({len(latencies)} events) one event at a time: median {statistics.median(latencies) * 1000:.1f} ms, '
                  f'p95 {latencies[int(len(latencies) * 0.95) - 1] * 1000:.1f} ms per save')
        session.events.append({'seq': len(session.events) + 1, 'ts': time.time(), 'kind': 'agent.completed',
                               'name': 'span_load', 'call_id': None, 'parent_call_id': None, 'payload': {}})
        session.seq, session.status = len(session.events), 'completed'
        store.save(session)
    finally:
        store.close()
    reopened = open_store(args.db)
    try:
        started = time.perf_counter()
        bodies = reopened.load()
        loaded = next(b for b in bodies if b['id'] == session.id)
        print(f'reloaded {len(bodies)} sessions in {time.perf_counter() - started:.2f}s; '
              f'session {session.id} has {len(loaded["events"])} events')
    finally:
        reopened.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

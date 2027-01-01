"""One-line summaries of captured sessions: what each run did, how it ended, and where it failed.

``python -m backend.overview`` prints the latest runs as a table, newest first, so you can
see at a glance which run to open. ``GET /api/overview`` returns the same rows for the UI.
Every number comes from captured events: model and tool calls, errors, provider-reported
tokens and ``cost_usd``. Nothing is estimated, and missing usage is shown as missing.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import Counter
from pathlib import Path

from .advisor.model import read_usage

FAILED_SUFFIXES = ('.error', '.failed')
TERMINAL = ('completed', 'failed', 'cancelled', 'interrupted')


def _failed(event) -> bool:
    p = event.get('payload') or {}
    return (str(event.get('kind', '')).endswith(FAILED_SUFFIXES) or bool(p.get('error') or p.get('exception'))
            or p.get('success') is False or p.get('status') in ('error', 'failed'))


def _message(event) -> str:
    if isinstance(event.get('error'), dict) and event['error'].get('message'):
        text = event['error']['message']
    else:
        p = event.get('payload') or {}
        text = p.get('error') or p.get('exception') or p.get('status') or 'failure reported'
    return ' '.join(str(text).split())[:200]


def _goal(events):
    for e in events:
        if e.get('kind') == 'agent.start':
            p = e.get('payload') or {}
            goal = p.get('goal')
            if isinstance(goal, dict):
                goal = goal.get('text') or goal.get('id')
            goal = goal or p.get('task')
            if goal:
                return ' '.join(str(goal).split())[:200]
    return None


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def format_duration(seconds) -> str:
    """250ms, 12.3s, 1m 15s or 1h 02m. Rounds before picking the unit, so 0.9996 reads 1.0s, not 1000ms.

    A negative value (a start stamped ahead of this clock) reads 0ms; a missing or non-finite one reads -.
    """
    if _num(seconds) is None:
        return '-'
    seconds = max(0.0, seconds)
    millis = round(seconds * 1000)
    if millis < 1000:
        return f'{millis}ms'
    tenths = round(seconds, 1)
    if tenths < 60:
        return f'{tenths:.1f}s'
    minutes, secs = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return f'{minutes}m {secs:02d}s'
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h {minutes:02d}m'


def summarize_session(body: dict) -> dict:
    events = [e for e in body.get('events') or [] if isinstance(e, dict)]
    stamps = [e['ts'] for e in events if _num(e.get('ts')) is not None]
    started, ended = (min(stamps), max(stamps)) if stamps else (None, None)
    tools = Counter(e.get('name') for e in events if e.get('kind') == 'tool.before')
    models = Counter(e.get('name') for e in events if e.get('kind') == 'llm.before')
    errors = [e for e in events if _failed(e)]
    # Group identified calls and keep anonymous results separate. Open calls
    # contribute to the coverage denominator even without a usage record.
    observed = {}
    anonymous_starts = 0
    anonymous_results = []
    cost = 0.0
    with_cost = 0
    for e in events:
        kind = e.get('kind', '')
        if kind == 'llm.before':
            if e.get('call_id'):
                observed.setdefault(e['call_id'], {})
            else:
                anonymous_starts += 1
        if not kind.startswith(('llm.', 'tool.')) or kind.endswith('.before'):
            continue
        p = e.get('payload') or {}
        u = read_usage(p)
        if kind.startswith('llm.'):
            fields = {k: _num(u[k]) for k in ('input', 'output')}
            if e.get('call_id'):
                record = observed.setdefault(e['call_id'], {})
                for key, value in fields.items():
                    if value is not None and value >= 0:
                        record.setdefault(key, set()).add(value)
            else:
                anonymous_results.append({key: {value} for key, value in fields.items()
                                          if value is not None and value >= 0})
        if _num(p.get('cost_usd')) is not None and p['cost_usd'] >= 0:
            with_cost += 1
            cost += p['cost_usd']
    usage_records = list(observed.values()) + anonymous_results
    # Anonymous results may correspond to anonymous starts; never double count
    # the matched portion, but keep unmatched starts in the denominator.
    denominator = len(observed) + max(anonymous_starts, len(anonymous_results))
    known = {key: [next(iter(r[key])) for r in usage_records if len(r.get(key, ())) == 1]
             for key in ('input', 'output')}
    coverage = {key: {'reported': len(values), 'calls': denominator}
                for key, values in known.items()}
    complete = denominator > 0 and all(len(values) == denominator for values in known.values())
    starts = Counter((e.get('kind', '').split('.')[0], e.get('call_id')) for e in events
                     if e.get('kind') in ('llm.before', 'tool.before') and e.get('call_id'))
    # An importer's `.incomplete` marker closes the record of a call but means it never finished.
    ends = {(e.get('kind', '').split('.')[0], e.get('call_id')) for e in events
            if e.get('kind', '').startswith(('llm.', 'tool.')) and not e.get('kind', '').endswith(('.before', '.incomplete'))}
    open_calls = sum(1 for key in starts if key not in ends)
    status = body.get('status') or 'unknown'
    row = {
        'id': body.get('id'), 'status': status, 'goal': _goal(events), 'metadata': body.get('metadata') or {},
        'started_at': started, 'ended_at': ended,
        'duration_s': round(ended - started, 3) if started is not None else None,
        'events': len(events), 'llm_calls': sum(models.values()), 'tool_calls': sum(tools.values()),
        'models': [m for m, _ in models.most_common()], 'top_tools': dict(tools.most_common(5)),
        'errors': len(errors), 'open_calls': open_calls,
        'first_error': errors and {'seq': errors[0].get('seq'), 'kind': errors[0].get('kind'),
                                   'name': errors[0].get('name'), 'message': _message(errors[0])} or None,
        'last_event': events and {'seq': events[-1].get('seq'), 'kind': events[-1].get('kind'),
                                  'name': events[-1].get('name')} or None,
        'input_tokens': sum(known['input']) if known['input'] else None,
        'output_tokens': sum(known['output']) if known['output'] else None,
        'token_coverage': coverage,
        'total_tokens': sum(map(sum, known.values())) if complete else None,
        'cost_usd': round(cost, 6) if with_cost else None,
    }
    row['headline'] = headline(row)
    return row


def headline(row: dict) -> str:
    verb = {'completed': 'Completed', 'failed': 'Failed', 'cancelled': 'Cancelled',
            'interrupted': 'Interrupted', 'paused': 'Paused', 'running': 'Running'}.get(row['status'], row['status'].capitalize())
    parts = [f"{verb} after {format_duration(row['duration_s'])}" if row['status'] in TERMINAL else
             f"{verb} for {format_duration(row['duration_s'])}",
             f"{row['llm_calls']} model and {row['tool_calls']} tool calls"]
    text = ': '.join(parts)
    if row['errors']:
        fe = row['first_error']
        text += f"; {row['errors']} error{'s' if row['errors'] != 1 else ''}, first in {fe['name']}: {fe['message'][:80]}"
    if row['open_calls']:
        text += f"; {row['open_calls']} call{'s' if row['open_calls'] != 1 else ''} never finished"
    if row['status'] not in TERMINAL and row['last_event']:
        text += f"; last event {row['last_event']['kind']} {row['last_event']['name']}"
    return text + '.'


def metadata_text(metadata) -> str:
    """Searchable text for session metadata: its JSON without ``\\uXXXX`` escapes, then every key and
    value as written, so non-ASCII text, quotes and backslashes (Windows paths) match as typed."""
    parts = [json.dumps(metadata, ensure_ascii=False, default=str)]

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                parts.append(str(key))
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif value is not None:
            parts.append(str(value))

    walk(metadata)
    return '\n'.join(parts)


def _matches(row, needle):
    hay = ' '.join(str(x) for x in (row['id'], row['goal'], metadata_text(row['metadata']),
                                     ' '.join(row['models']), ' '.join(map(str, row['top_tools'])),
                                     (row['first_error'] or {}).get('message')) if x is not None).lower()
    return needle.lower() in hay


def overview(bodies, *, status=None, query=None, errors=None, since=None, limit=50) -> dict:
    """Rows newest first, filtered by status, text (id, goal, metadata, models, tools, first error),
    whether the run had errors, and start time (epoch seconds)."""
    rows = [summarize_session(b) for b in bodies if not (b.get('metadata') or {}).get('analysis')]
    totals = Counter(r['status'] for r in rows)
    if status:
        wanted = {status} if isinstance(status, str) else set(status)
        rows = [r for r in rows if r['status'] in wanted]
    if query:
        rows = [r for r in rows if _matches(r, query)]
    if errors is not None:
        rows = [r for r in rows if bool(r['errors']) == errors]
    if since is not None:
        rows = [r for r in rows if r['started_at'] is not None and r['started_at'] >= since]
    rows.sort(key=lambda r: r['started_at'] or 0, reverse=True)
    return {'sessions': rows[:limit], 'matched': len(rows), 'total': sum(totals.values()),
            'by_status': dict(sorted(totals.items()))}


def _short(value, width):
    text = '' if value is None else str(value)
    return text if len(text) <= width else text[:width - 1] + '…'


def _count_line(report: dict, verb: str, statuses: bool = True) -> str:
    """Footer for the table and Markdown: how many rows are listed, how many matched, how many exist.

    When ``limit`` cut the list, the rows listed are fewer than the matches, so the count says so
    rather than calling every match shown.
    """
    by_status = ', '.join(f'{k} {v}' for k, v in report['by_status'].items())
    status_note = f' ({by_status})' if by_status and statuses else ''
    listed, matched, total = len(report['sessions']), report['matched'], report['total']
    if listed >= matched:
        return f'{matched} of {total} sessions{verb}{status_note}.'
    return (f'{listed} of {matched} matching sessions{verb}; {total} in total{status_note}. '
            'Raise --limit to see more.')


def to_table(report: dict, now=None) -> str:
    header = f"{'SESSION':<10} {'STATUS':<11} {'AGE':>7} {'TIME':>8} {'LLM':>4} {'TOOL':>4} {'ERR':>3} {'TOKENS':>9}  SUMMARY"
    lines = [header]
    now = time.time() if now is None else now
    for r in report['sessions']:
        age = format_duration(now - r['started_at']) if r['started_at'] else '-'
        tokens = f"{r['total_tokens']:,}" if r['total_tokens'] is not None else '-'
        if r['total_tokens'] is None and any(r[key] is not None for key in ('input_tokens', 'output_tokens')):
            def field(key):
                value = r[f'{key}_tokens']
                c = r['token_coverage'][key]
                return f"{value if value is not None else '?'} ({c['reported']}/{c['calls']})"
            tokens = f"in {field('input')}; out {field('output')}"
        detail = r['goal'] or ''
        if r['first_error']:
            detail = f"{r['first_error']['name']}: {r['first_error']['message']}" + (f' | {detail}' if detail else '')
        lines.append(f"{_short(r['id'], 10):<10} {r['status']:<11} {age:>7} {format_duration(r['duration_s']):>8} "
                     f"{r['llm_calls']:>4} {r['tool_calls']:>4} {r['errors']:>3} {tokens:>9}  {_short(detail, 70)}")
    lines.append(_count_line(report, ' shown'))
    return '\n'.join(lines) + '\n'


def to_markdown(report: dict) -> str:
    lines = ['| Session | Status | Duration | Model calls | Tool calls | Errors | Summary |', '|---|---|---:|---:|---:|---:|---|']
    for r in report['sessions']:
        lines.append(f"| `{r['id']}` | {r['status']} | {format_duration(r['duration_s'])} | {r['llm_calls']} | "
                     f"{r['tool_calls']} | {r['errors']} | {r['headline'].replace('|', '/')} |")
    lines.append('')
    lines.append(_count_line(report, '', statuses=False))
    return '\n'.join(lines) + '\n'


def _default_db():
    if os.environ.get('AGENT_TRACER_DB'):
        return os.environ['AGENT_TRACER_DB']
    for candidate in (Path('data/agent-tracer.sqlite3'), Path.home() / '.agent-tracer' / 'agent-tracer.sqlite3'):
        if candidate.exists():
            return str(candidate)
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.overview', description='Summaries of recent agent runs.')
    parser.add_argument('--db', help='SQLite trace store (default: AGENT_TRACER_DB or the usual locations)')
    parser.add_argument('--status', action='append', help='Only this status (repeatable): completed, failed, ...')
    parser.add_argument('--query', '-q', help='Text in the id, goal, metadata, models, tools or first error')
    parser.add_argument('--errors', action='store_true', help='Only runs with at least one error')
    parser.add_argument('--since-hours', type=float, help='Only runs that started in the last N hours')
    parser.add_argument('--limit', '-n', type=int, default=20)
    parser.add_argument('--format', choices=('table', 'md', 'json'), default='table')
    args = parser.parse_args(argv)
    db = args.db or _default_db()
    if not db or not Path(db).exists():
        parser.error('no trace database: pass --db or set AGENT_TRACER_DB')
    from .storage import SQLiteStore
    store = SQLiteStore(db)
    try:
        bodies = store.load()
    finally:
        store.close()
    since = time.time() - args.since_hours * 3600 if args.since_hours is not None else None
    report = overview(bodies, status=args.status, query=args.query, errors=True if args.errors else None,
                      since=since, limit=max(1, args.limit))
    if args.format == 'json':
        sys.stdout.write(json.dumps(report, indent=2, default=str) + '\n')
    else:
        sys.stdout.write(to_markdown(report) if args.format == 'md' else to_table(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

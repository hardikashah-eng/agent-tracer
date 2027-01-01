"""Token and cost totals per model and per tool for captured sessions.

Reported numbers always win: a completion event's ``cost_usd`` is used as is. When a model
call reports token usage but no cost, the cost can be *inferred* from a price table you
supply (``AGENT_TRACER_PRICES`` or ``--prices``). Nothing is guessed from text length, and
calls with no usage or no matching price stay unpriced and are listed as such.

Price table (USD per million tokens)::

    {"models": [
      {"match": "^claude-sonnet-4", "input": 3.0, "output": 15.0, "cached_input": 0.3,
       "tiers": [{"min_input_tokens": 200000, "input": 6.0, "output": 22.5}],
       "source": "provider pricing page", "as_of": "2026-12-01"}
    ]}

``match`` is a regular expression searched in the model name (case-insensitive). The first
matching entry wins, so put specific patterns before general ones. Cached input tokens are a
subset of input tokens: they are charged at ``cached_input`` (or ``input`` when absent) and the
rest at ``input``. Reasoning tokens are a subset of output tokens and are not charged again.
A tier applies to one call when that call's input tokens reach ``min_input_tokens``; the
highest qualifying tier wins and inherits any price it does not set.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

PRICE_KEYS = ('input', 'output', 'cached_input')
FAILED_KINDS = ('.error', '.failed')


def _num(*values):
    for v in values:
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0:
            return v
    return None


def call_usage(payload: dict) -> dict:
    """Provider-reported usage from one event payload; missing values stay None (not zero)."""
    raw = payload.get('usage')
    if raw is None:
        raw = payload.get('tokens')
    if _num(raw) is not None:  # a bare number is a total
        return {'input': None, 'output': None, 'cached': None, 'reasoning': None, 'total': raw}
    u = raw if isinstance(raw, dict) else {}
    in_details = u.get('input_tokens_details') or u.get('prompt_tokens_details') or {}
    out_details = u.get('output_tokens_details') or u.get('completion_tokens_details') or {}
    in_details = in_details if isinstance(in_details, dict) else {}
    out_details = out_details if isinstance(out_details, dict) else {}
    usage = {
        'input': _num(u.get('input'), u.get('input_tokens'), u.get('prompt_tokens')),
        'output': _num(u.get('output'), u.get('output_tokens'), u.get('completion_tokens')),
        'cached': _num(u.get('cached'), u.get('cached_input'), u.get('cache_read_input_tokens'),
                       in_details.get('cached_tokens')),
        'reasoning': _num(u.get('reasoning'), u.get('reasoning_tokens'), out_details.get('reasoning_tokens')),
        'total': _num(u.get('total'), u.get('total_tokens')),
    }
    if usage['total'] is None and (usage['input'] is not None or usage['output'] is not None):
        usage['total'] = (usage['input'] or 0) + (usage['output'] or 0)
    return usage


def load_prices(source) -> list[dict]:
    """Validate a price table (path, dict or list). Raises ValueError with a readable reason."""
    if source is None:
        return []
    if isinstance(source, (str, Path)):
        try:
            source = json.loads(Path(source).read_text(encoding='utf-8'))
        except OSError as exc:
            raise ValueError(f'Cannot read price table: {exc}') from exc
    entries = source.get('models') if isinstance(source, dict) else source
    if not isinstance(entries, list):
        raise ValueError('Price table must be a list or {"models": [...]}')
    prices = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get('match'), str) or not entry['match']:
            raise ValueError(f'Price entry {i} needs a "match" pattern')
        try:
            pattern = re.compile(entry['match'], re.I)
        except re.error as exc:
            raise ValueError(f'Price entry {i} has an invalid pattern: {exc}') from exc
        if _num(entry.get('input')) is None or _num(entry.get('output')) is None:
            raise ValueError(f'Price entry {i} needs non-negative "input" and "output" prices per million tokens')
        tiers = entry.get('tiers') or []
        if not isinstance(tiers, list) or any(not isinstance(t, dict) or _num(t.get('min_input_tokens')) is None
                                              for t in tiers):
            raise ValueError(f'Price entry {i} has tiers without "min_input_tokens"')
        for t in tiers:
            for k in PRICE_KEYS:
                if k in t and _num(t[k]) is None:
                    raise ValueError(f'Price entry {i} tier has an invalid "{k}" price')
        if 'cached_input' in entry and _num(entry['cached_input']) is None:
            raise ValueError(f'Price entry {i} has an invalid "cached_input" price')
        prices.append({**entry, '_pattern': pattern, '_index': i,
                       'tiers': sorted(tiers, key=lambda t: t['min_input_tokens'])})
    return prices


def configured_prices() -> list[dict]:
    path = os.environ.get('AGENT_TRACER_PRICES')
    return load_prices(path) if path else []


def match_price(model: str | None, prices: list[dict]) -> dict | None:
    if not model:
        return None
    return next((p for p in prices if p['_pattern'].search(model)), None)


def infer_cost(usage: dict, price: dict) -> float | None:
    """Cost in USD for one call, or None when the usage cannot be split into input and output."""
    if usage['input'] is None and usage['output'] is None:
        return None
    rates = {k: price.get(k) for k in PRICE_KEYS}
    for tier in price['tiers']:
        if (usage['input'] or 0) >= tier['min_input_tokens']:
            rates.update({k: tier[k] for k in PRICE_KEYS if k in tier})
    input_tokens = usage['input'] or 0
    cached = min(usage['cached'] or 0, input_tokens)
    cached_rate = rates['cached_input'] if rates['cached_input'] is not None else rates['input']
    cost = ((input_tokens - cached) * rates['input'] + cached * cached_rate
            + (usage['output'] or 0) * rates['output']) / 1_000_000
    return round(cost, 8)


def _model_of(start, end):
    for event in (end, start):
        if event:
            p = event.get('payload') or {}
            for key in ('response_model', 'model'):
                if isinstance(p.get(key), str) and p[key].strip():
                    return p[key].strip()
    return (start or end or {}).get('name') or 'unknown'


def _pair_calls(events, family):
    """Match <family>.before with its completion by call_id, else by name in order.

    An end with a call_id that matches no open call is an orphan: it never takes an open call that
    carries another id. An end without a call_id finishes the oldest open call of its name, preferring
    one whose start had no id either. The tracer stamps an id on every start but leaves an end
    unstamped when it cannot tell which same-name call it finishes, and the advisor's build_trace
    pairs such ends in the same order.
    """
    calls, open_by_id, open_by_name = [], {}, defaultdict(list)
    for e in events:
        kind = e.get('kind', '')
        if not kind.startswith(family + '.'):
            continue
        suffix = kind.split('.', 1)[1]
        if suffix == 'before':
            call = {'start': e, 'end': None}
            calls.append(call)
            if e.get('call_id'):
                open_by_id[e['call_id']] = call
            open_by_name[e.get('name')].append(call)
        elif suffix in ('after', 'error', 'failed', 'incomplete'):
            call = open_by_id.pop(e.get('call_id'), None) if e.get('call_id') else None
            queue = open_by_name[e.get('name')]
            if call is None:
                call = next((c for c in queue if c['end'] is None and not c['start'].get('call_id')), None)
            if call is None and not e.get('call_id'):
                call = next((c for c in queue if c['end'] is None), None)
                if call is not None:  # its own id-carrying end, if one comes later, is then an orphan
                    open_by_id.pop(call['start'].get('call_id'), None)
            if call is None:  # completion without a captured start
                call = {'start': None, 'end': e}
                calls.append(call)
            else:
                call['end'] = e
                if call in queue:
                    queue.remove(call)
    return calls


def _failed(event):
    if not event:
        return False
    p = event.get('payload') or {}
    return (event.get('kind', '').endswith(FAILED_KINDS) or bool(p.get('error') or p.get('exception'))
            or p.get('success') is False or p.get('status') in ('error', 'failed'))


def _incomplete(event):
    """An importer's `.incomplete` marker: the log ended while this call was still running."""
    return bool(event) and str(event.get('kind', '')).endswith('.incomplete')


def _duration(call):
    s, e = call['start'], call['end']
    if s and e and not _incomplete(e) and isinstance(s.get('ts'), (int, float)) and isinstance(e.get('ts'), (int, float)):
        return max(0.0, (e['ts'] - s['ts']) * 1000)
    return None


def _blank_bucket():
    return {'calls': 0, 'errors': 0, 'input_tokens': 0, 'output_tokens': 0, 'cached_input_tokens': 0,
            'reasoning_tokens': 0, 'total_tokens': 0, 'calls_with_usage': 0, 'reported_cost_usd': 0.0,
            'inferred_cost_usd': 0.0, 'unpriced_calls': 0, 'duration_ms': 0.0}


def _add(bucket, call):
    bucket['calls'] += 1
    bucket['errors'] += call['failed']
    u = call['usage']
    if any(u[k] is not None for k in ('input', 'output', 'total')):
        bucket['calls_with_usage'] += 1
    for key, field in (('input', 'input_tokens'), ('output', 'output_tokens'), ('cached', 'cached_input_tokens'),
                       ('reasoning', 'reasoning_tokens'), ('total', 'total_tokens')):
        bucket[field] += u[key] or 0
    if call['cost_source'] == 'reported':
        bucket['reported_cost_usd'] += call['cost_usd']
    elif call['cost_source'] == 'inferred':
        bucket['inferred_cost_usd'] += call['cost_usd']
    elif call['family'] == 'llm' and call['has_usage']:
        bucket['unpriced_calls'] += 1
    bucket['duration_ms'] += call['duration_ms'] or 0


# Bucket sums keep the precision infer_cost gives one call (8 decimal places, i.e. one token at
# $0.01 per million). Rounding coarser than that turned a priced bucket under $0.0000005 into 0,
# which then printed as '-' with no cost source, as if the calls had never been priced.
COST_DECIMALS = 8


def _finish(bucket):
    out = dict(bucket)
    out['reported_cost_usd'] = round(out['reported_cost_usd'], COST_DECIMALS)
    out['inferred_cost_usd'] = round(out['inferred_cost_usd'], COST_DECIMALS)
    out['cost_usd'] = round(out['reported_cost_usd'] + out['inferred_cost_usd'], COST_DECIMALS)
    out['duration_ms'] = round(out['duration_ms'], 1)
    return out


def session_usage(events: list, prices: list[dict] | None = None, session_id: str | None = None) -> dict:
    """Per-call, per-model and per-tool usage for one session's events."""
    prices = prices or []
    calls = []
    for family in ('llm', 'tool'):
        for pair in _pair_calls(events, family):
            start, end = pair['start'], pair['end']
            payload = (end or start or {}).get('payload') or {}
            usage = call_usage(payload)
            has_usage = any(usage[k] is not None for k in ('input', 'output', 'total'))
            reported = _num(payload.get('cost_usd'))
            cost, source, price_match = None, None, None
            model = _model_of(start, end) if family == 'llm' else None
            if reported is not None:
                cost, source = reported, 'reported'
            elif family == 'llm' and has_usage:
                price = match_price(model, prices)
                inferred = infer_cost(usage, price) if price else None
                if inferred is not None:
                    cost, source, price_match = inferred, 'inferred', price['match']
            calls.append({'family': family, 'name': (start or end).get('name'), 'model': model,
                          'call_id': (start or end).get('call_id'), 'start_seq': start and start.get('seq'),
                          'end_seq': end and end.get('seq'), 'open': end is None or _incomplete(end), 'failed': _failed(end),
                          'usage': usage, 'has_usage': has_usage, 'cost_usd': cost, 'cost_source': source,
                          'price_match': price_match, 'duration_ms': _duration(pair)})
    calls.sort(key=lambda c: (c['start_seq'] or c['end_seq'] or 0))
    by_model, by_tool, total = defaultdict(_blank_bucket), defaultdict(_blank_bucket), _blank_bucket()
    for call in calls:
        _add(by_model[call['model']] if call['family'] == 'llm' else by_tool[call['name']], call)
        _add(total, call)
    unpriced = sorted({c['model'] for c in calls if c['family'] == 'llm' and c['has_usage'] and c['cost_source'] is None})
    rank = lambda item: (-(item[1]['cost_usd']), -item[1]['total_tokens'], -item[1]['calls'], item[0])
    return {
        'session_id': session_id,
        'totals': _finish(total),
        'by_model': dict(sorted(((k, _finish(v)) for k, v in by_model.items()), key=rank)),
        'by_tool': dict(sorted(((k, _finish(v)) for k, v in by_tool.items()), key=rank)),
        'calls': calls,
        'unpriced_models': unpriced,
        'price_table_entries': len(prices),
        'notes': _notes(prices, unpriced),
    }


def _notes(prices, unpriced):
    notes = ['Token counts are provider-reported only; calls without usage add nothing and are not estimated.',
             'Cached input and reasoning tokens are subsets of input and output tokens.']
    if prices:
        notes.append('Inferred costs use your price table; check it against your provider and contract.')
    else:
        notes.append('No price table loaded: only costs reported in cost_usd are shown. Set AGENT_TRACER_PRICES to infer the rest.')
    if unpriced:
        notes.append('Some model calls have usage but no price: ' + ', '.join(unpriced) + '.')
    return notes


def sessions_usage(bodies: list[dict], prices: list[dict] | None = None) -> dict:
    """Totals across sessions, with per-session totals, per-model and per-tool rollups."""
    reports = [session_usage(b.get('events', []), prices, str(b.get('id', i))) for i, b in enumerate(bodies)]
    by_model, by_tool, total = defaultdict(_blank_bucket), defaultdict(_blank_bucket), _blank_bucket()
    for r in reports:
        for call in r['calls']:
            _add(by_model[call['model']] if call['family'] == 'llm' else by_tool[call['name']], call)
            _add(total, call)
    rank = lambda item: (-(item[1]['cost_usd']), -item[1]['total_tokens'], -item[1]['calls'], item[0])
    unpriced = sorted({m for r in reports for m in r['unpriced_models']})
    return {
        'sessions': [{'session_id': r['session_id'], **r['totals']} for r in reports],
        'totals': _finish(total),
        'by_model': dict(sorted(((k, _finish(v)) for k, v in by_model.items()), key=rank)),
        'by_tool': dict(sorted(((k, _finish(v)) for k, v in by_tool.items()), key=rank)),
        'unpriced_models': unpriced,
        'price_table_entries': len(prices or []),
        'notes': _notes(prices or [], unpriced),
    }


def _money(value):
    """Format a USD amount; a cost under $0.0001 keeps its digits instead of printing as $0.0000."""
    if not value:
        return '-'
    if abs(value) >= 0.0001:
        return f'${value:,.4f}'
    if abs(value) >= 0.000001:
        return f'${value:.6f}'
    return '<$0.000001' if value > 0 else '>-$0.000001'


def to_markdown(report: dict) -> str:
    t = report['totals']
    lines = ['# Token and cost usage', '',
             f"**{t['calls']} calls** · {t['input_tokens']:,} input · {t['output_tokens']:,} output · "
             f"{t['cached_input_tokens']:,} cached input · cost {_money(t['cost_usd'])} "
             f"(reported {_money(t['reported_cost_usd'])}, inferred {_money(t['inferred_cost_usd'])})", '']
    for title, key in (('By model', 'by_model'), ('By tool', 'by_tool')):
        rows = report[key]
        if not rows:
            continue
        lines += [f'## {title}', '', '| Name | Calls | Errors | Input | Output | Cached | Cost | Source | Time (ms) |',
                  '|---|---:|---:|---:|---:|---:|---:|---|---:|']
        for name, b in rows.items():
            source = '/'.join(s for s, v in (('reported', b['reported_cost_usd']), ('inferred', b['inferred_cost_usd'])) if v)
            if b['unpriced_calls']:
                source = (source + ' + ' if source else '') + f"{b['unpriced_calls']} unpriced"
            lines.append(f"| {name} | {b['calls']} | {b['errors']} | {b['input_tokens']:,} | {b['output_tokens']:,} | "
                         f"{b['cached_input_tokens']:,} | {_money(b['cost_usd'])} | {source or '-'} | {b['duration_ms']:,.0f} |")
        lines.append('')
    if 'sessions' in report and len(report['sessions']) > 1:
        lines += ['## By session', '', '| Session | Calls | Input | Output | Cost |', '|---|---:|---:|---:|---:|']
        for s in report['sessions']:
            lines.append(f"| {s['session_id']} | {s['calls']} | {s['input_tokens']:,} | {s['output_tokens']:,} | {_money(s['cost_usd'])} |")
        lines.append('')
    lines += ['## Notes', ''] + [f'- {n}' for n in report['notes']]
    return '\n'.join(lines) + '\n'


def _default_db():
    if os.environ.get('AGENT_TRACER_DB'):
        return os.environ['AGENT_TRACER_DB']
    for candidate in (Path('data/agent-tracer.sqlite3'), Path.home() / '.agent-tracer' / 'agent-tracer.sqlite3'):
        if candidate.exists():
            return str(candidate)
    return None


def _read_bodies(inputs, db, session_ids):
    # Same file formats as the safety CLI, a bare event list included; that loader raises ValueError otherwise.
    from .advisor.model import load_sessions
    bodies = []
    for path in inputs:
        obj = json.loads(Path(path).read_text(encoding='utf-8'))
        sessions = load_sessions(obj)
        bare = isinstance(obj, list) and len(sessions) == 1 and sessions[0]['events'] is obj
        for i, item in enumerate(sessions):
            sid = Path(path).stem if bare else item.get('id') or f'{Path(path).stem}-{i}'
            bodies.append({'id': sid, 'events': item.get('events') or []})
    if db:
        from .storage import SQLiteStore
        store = SQLiteStore(db)
        try:
            bodies.extend(b for b in store.load() if not (b.get('metadata') or {}).get('analysis'))
        finally:
            store.close()
    if session_ids:
        bodies = [b for b in bodies if b['id'] in session_ids]
    return bodies


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.usage',
                                     description='Token and cost totals per model and per tool.')
    parser.add_argument('inputs', nargs='*', help='Session JSON files ({id, events}, a list, or {sessions: [...]})')
    parser.add_argument('--db', help='Agent Tracer SQLite database (default: AGENT_TRACER_DB or the usual locations)')
    parser.add_argument('--session', action='append', default=[], help='Only this session ID (repeatable)')
    parser.add_argument('--prices', help='Price table JSON (default: AGENT_TRACER_PRICES)')
    parser.add_argument('--format', choices=('md', 'json'), default='md')
    parser.add_argument('-o', '--output', help='Write the report here instead of stdout')
    args = parser.parse_args(argv)
    db = args.db or (None if args.inputs else _default_db())
    if not args.inputs and not db:
        parser.error('provide session files or --db')
    try:
        prices = load_prices(args.prices) if args.prices else configured_prices()
    except ValueError as exc:
        parser.error(str(exc))
    try:
        bodies = _read_bodies(args.inputs, db, set(args.session))
    except (OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    report = sessions_usage(bodies, prices)
    text = json.dumps(report, indent=2, default=str) if args.format == 'json' else to_markdown(report)
    if args.output:
        Path(args.output).write_text(text, encoding='utf-8')
    else:
        sys.stdout.write(text if text.endswith('\n') else text + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

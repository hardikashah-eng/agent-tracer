"""CLI: python -m backend.advisor [files...] [--db path] [--otel] [--catalog tools.json] [--format html|md|json] [-o out]"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

from . import AdvisorConfig, JudgeOptions, analyze_sessions, load_sessions
from .judge import judge_from_env
from .ledger import JSONLedger, make_entry
from .otel import spans_to_sessions
from .verify import evaluate_plan
from .report import to_html, to_markdown

PROG = 'python -m backend.advisor'


def _fail(message: str):
    """Report a bad input file the way argparse reports a bad argument: one line on stderr, exit 2."""
    print(f'{PROG}: error: {message}', file=sys.stderr)
    raise SystemExit(2)


def _load_json(path: str, what: str, expect: type | None = None):
    """Read a JSON file named on the command line, failing cleanly when it is missing, unreadable,
    not UTF-8, not JSON, or (with expect) not the top-level type the option needs."""
    try:
        text = Path(path).read_text(encoding='utf-8')
    except FileNotFoundError:
        _fail(f'{what} {path}: no such file')
    except IsADirectoryError:
        _fail(f'{what} {path}: is a directory')
    except UnicodeDecodeError:
        _fail(f'{what} {path}: not UTF-8 text')
    except OSError as exc:
        _fail(f'{what} {path}: cannot read ({exc.strerror or exc})')
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        _fail(f'{what} {path}: invalid JSON at line {exc.lineno} column {exc.colno}: {exc.msg}')
    if expect is not None and not isinstance(obj, expect):
        _fail(f'{what} {path}: expected a JSON {"object" if expect is dict else "array"}, got {type(obj).__name__}')
    return obj


def _load_session_file(path: str, otel: bool):
    """A session file must be an OTLP/JSON export (a JSON object) or something load_sessions accepts."""
    obj = _load_json(path, 'session file')
    if otel or (isinstance(obj, dict) and 'resourceSpans' in obj):
        if not isinstance(obj, dict):
            _fail(f'session file {path}: expected an OTLP/JSON export object, got {type(obj).__name__}')
    else:
        try:
            load_sessions(obj)
        except ValueError as exc:
            _fail(f'session file {path}: {exc}')
    return obj


def _scope_item(value: str) -> str:
    """--scope KEY=VALUE: reject a missing '=' or an empty key at parse time instead of crashing later."""
    key, sep, _ = value.partition('=')
    if not sep or not key:
        raise argparse.ArgumentTypeError(f'expected KEY=VALUE, got {value!r}')
    return value


def _advisor_config(path: str) -> AdvisorConfig:
    """--config: a JSON object of AdvisorConfig thresholds; unknown names or non-numeric values are input errors."""
    overrides = _load_json(path, '--config', dict)
    fields = {f.name: f.type for f in dataclasses.fields(AdvisorConfig)}
    unknown = sorted(set(overrides) - set(fields))
    if unknown:
        _fail(f'--config {path}: unknown setting(s) {", ".join(unknown)}; valid: {", ".join(fields)}')
    for name, value in overrides.items():
        wanted = (int,) if fields[name] in (int, 'int') else (int, float)
        if isinstance(value, bool) or not isinstance(value, wanted):
            _fail(f'--config {path}: {name} must be {"an integer" if wanted == (int,) else "a number"}, got {value!r}')
    return AdvisorConfig(**overrides)


def _check_plan(path: str) -> dict:
    """--evaluate-plan: the verification plan object that --format json emits under verification_plans."""
    plan = _load_json(path, '--evaluate-plan', dict)
    metric, design = plan.get('primary_metric'), plan.get('design')
    missing = [k for k, ok in (('experiment_id', 'experiment_id' in plan),
                               ('primary_metric.name', isinstance(metric, dict) and 'name' in metric),
                               ('primary_metric.expected_delta_per_task',
                                isinstance(metric, dict) and isinstance(metric.get('expected_delta_per_task'), (int, float))),
                               ('design.pairs_required',
                                isinstance(design, dict) and isinstance(design.get('pairs_required'), (int, float))))
               if not ok]
    if missing:
        _fail(f'--evaluate-plan {path}: not a verification plan (missing or invalid: {", ".join(missing)})')
    return plan


def _is_event_list(obj) -> bool:
    """A bare list of events: load_sessions names it 'session', which says nothing about where it came from."""
    return isinstance(obj, list) and bool(obj) and isinstance(obj[0], dict) and 'kind' in obj[0]


def _unique_ids(sessions: list[dict]) -> list[dict]:
    """Every session needs its own id: per-session findings, affected-session counts and session
    metrics are keyed by it, so two sessions sharing an id are counted as one and their waste merged."""
    seen: dict[str, int] = {}
    for s in sessions:
        base = str(s['id'])
        n = seen.get(base, 0) + 1
        seen[base] = n
        if n > 1:
            candidate = f'{base}#{n}'
            while candidate in seen:
                n += 1
                candidate = f'{base}#{n}'
            seen[base] = n
            seen[candidate] = 1
            s['id'] = candidate
    return sessions


def _read_sessions(args) -> list[dict]:
    sessions = []
    for path in args.inputs:
        obj = _load_session_file(path, args.otel)
        if args.otel or (isinstance(obj, dict) and 'resourceSpans' in obj):
            sessions.extend(spans_to_sessions(obj))
        else:
            stem = Path(path).stem
            loaded = load_sessions(obj)
            for i, s in enumerate(loaded, 1):
                if _is_event_list(obj) or not s.get('id'):
                    s['id'] = stem if len(loaded) == 1 else f'{stem}-{i}'
                sessions.append(s)
    if args.db:
        from ..storage import SQLiteStore
        store = SQLiteStore(args.db)
        try:
            sessions.extend(b for b in store.load() if not (b.get('metadata') or {}).get('analysis'))
        finally:
            store.close()
    return _unique_ids(sessions)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog=PROG, description='Cross-session harness advisor.')
    parser.add_argument('inputs', nargs='*', help='Session JSON files ({id, events} or lists) or OTLP/JSON exports')
    parser.add_argument('--db', help='Agent Tracer SQLite database to include')
    parser.add_argument('--otel', action='store_true', help='Treat inputs as OTLP/JSON span exports')
    parser.add_argument('--catalog', help='Tool catalog JSON (ownership, transport, kind, definition_tokens)')
    parser.add_argument('--config', help='JSON overrides for AdvisorConfig thresholds')
    parser.add_argument('--format', choices=('html', 'md', 'json'), default='md')
    parser.add_argument('--judge', action='store_true', help='Use the LLM judge configured via AGENT_TRACER_JUDGE* variables')
    parser.add_argument('--judge-max', type=int, default=25, help='Max tool calls sent to the judge for tool-selection review')
    parser.add_argument('--plans', type=int, default=3, help='Verification plans for the top N recommendations (0 disables)')
    parser.add_argument('--evaluate-plan', metavar='PLAN_JSON', help='Evaluate a verification plan against tagged sessions')
    parser.add_argument('--ledger', metavar='LEDGER_JSON', help='Savings ledger file to evaluate (and update with --apply)')
    parser.add_argument('--apply', metavar='RECOMMENDATION_ID', help='Record a recommendation as applied in --ledger')
    parser.add_argument('--applied-at', type=float, help='Unix time the change took effect (default: now)')
    parser.add_argument('--scope', action='append', default=[], type=_scope_item, metavar='KEY=VALUE', help='Ledger scope: session metadata filter')
    parser.add_argument('--note', default='', help='Ledger note')
    parser.add_argument('-o', '--output', help='Write to file instead of stdout')
    args = parser.parse_args(argv)
    if not args.inputs and not args.db:
        parser.error('provide session files and/or --db')
    sessions = _read_sessions(args)
    if not sessions:
        print('No sessions found.', file=sys.stderr)
        return 1
    catalog = _load_json(args.catalog, '--catalog', dict) if args.catalog else {}
    config = _advisor_config(args.config) if args.config else AdvisorConfig()
    plan = _check_plan(args.evaluate_plan) if args.evaluate_plan else None
    judge = None
    if args.judge:
        judge = judge_from_env()
        if judge is None:
            parser.error('--judge requires AGENT_TRACER_JUDGE (openai|anthropic) and related variables')
    ledger = JSONLedger(args.ledger) if args.ledger else None
    if ledger and ledger.path.exists():
        _load_json(args.ledger, '--ledger', list)
    if args.apply and not ledger:
        parser.error('--apply requires --ledger')
    report = analyze_sessions(sessions, catalog, config, judge=judge, judge_options=JudgeOptions(max_tool_selection=args.judge_max),
                              plans=args.plans, ledger=ledger.list() if ledger else None)
    if plan is not None:
        sys.stdout.write(json.dumps(evaluate_plan(plan, report['session_metrics']), indent=2) + '\n')
        return 0
    if args.apply:
        scope = dict(item.split('=', 1) for item in args.scope)
        try:
            entry = ledger.add(make_entry(report, args.apply, applied_at=args.applied_at, scope=scope, note=args.note))
        except KeyError as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"Recorded {entry['recommendation_id']} as applied (ledger id {entry['id']}); "
              f"baseline from {entry['baseline']['sessions']} sessions.")
        return 0
    out = {'html': to_html, 'md': to_markdown}.get(args.format, lambda r: json.dumps(r, indent=2, default=str))(report)
    if args.output:
        try:
            Path(args.output).write_text(out, encoding='utf-8')
        except OSError as exc:
            _fail(f'-o {args.output}: cannot write ({exc.strerror or exc})')
        print(f"Wrote {args.format} report for {len(sessions)} sessions with {len(report['recommendations'])} recommendations to {args.output}")
    else:
        sys.stdout.write(out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

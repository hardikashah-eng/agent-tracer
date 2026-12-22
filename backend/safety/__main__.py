"""CLI and CI gate: python -m backend.safety [files...] [--db path] --manifest safety.json [--requirements reqs.json] [--format md|json] [--strict]

Exit codes: 0 pass (or no code changes), 1 gate failed, 2 no sessions, bad input, or a report that
could not be written (a failed gate still exits 1). Missing parent directories of -o are created.
With --require-review, a change still waiting for its independent review also fails the gate.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..advisor.model import load_sessions
from . import check_sessions, load_baseline, load_manifest, to_markdown


def _read_sessions(args) -> list[dict]:
    sessions = []
    for path in args.inputs:
        for s in load_sessions(json.loads(Path(path).read_text(encoding='utf-8'))):
            s.setdefault('id', Path(path).stem)
            sessions.append(s)
    if args.db:
        from ..storage import SQLiteStore
        store = SQLiteStore(args.db)
        try:
            sessions.extend(b for b in store.load() if not (b.get('metadata') or {}).get('analysis'))
        finally:
            store.close()
    if args.session:
        sessions = [s for s in sessions if s.get('id') in set(args.session)]
    return sessions


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.safety', description='ISO 26262 evidence check for agent sessions.')
    parser.add_argument('inputs', nargs='*', help='Session JSON files ({id, events} or lists of them)')
    parser.add_argument('--db', help='Agent Tracer SQLite database to include')
    parser.add_argument('--session', action='append', default=[], help='Only check these session IDs (repeatable)')
    parser.add_argument('--manifest', help='Safety manifest JSON (components, ASIL, requirements); defaults treat all code as QM')
    parser.add_argument('--requirements', help='Requirements baseline JSON; enables requirement cross-checks (REQ rules)')
    parser.add_argument('--format', choices=('md', 'json'), default='md')
    parser.add_argument('--strict', action='store_true', help='Warnings also fail the gate')
    parser.add_argument('--require-review', action='store_true', help='A pending independent review fails the gate')
    parser.add_argument('-o', '--output', help='Write the report to a file instead of stdout')
    args = parser.parse_args(argv)
    if not args.inputs and not args.db:
        parser.error('provide session files and/or --db')
    try:
        manifest = load_manifest(args.manifest)
        baseline = load_baseline(args.requirements, manifest.get('approved_statuses')) if args.requirements else None
        sessions = _read_sessions(args)
    except (OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if not sessions:
        print('No sessions found.', file=sys.stderr)
        return 2
    result = check_sessions(sessions, manifest, strict=args.strict, requirements=baseline)
    out = to_markdown(result) if args.format == 'md' else json.dumps(result, indent=2, default=str) + '\n'
    failed = result['verdict'] == 'fail' or (args.require_review and result['verdict'] == 'pending_review')
    code = 1 if failed else 0
    if args.output:
        if _write_report(Path(args.output), out):
            print(f"Wrote {args.format} report for {len(sessions)} session(s); verdict {result['verdict']} -> {args.output}")
        else:
            # The gate ran: keep its verdict visible, and never let a write error pass as a clean exit.
            print(f"verdict {result['verdict']} (report not written)", file=sys.stderr)
            code = code or 2
    else:
        sys.stdout.write(out)
    return code


def _write_report(path: Path, text: str) -> bool:
    """Write the report, creating missing parent directories; report an OSError instead of raising it."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    except OSError as exc:
        print(f'error: cannot write report to {path}: {exc}', file=sys.stderr)
        return False
    return True


if __name__ == '__main__':
    raise SystemExit(main())

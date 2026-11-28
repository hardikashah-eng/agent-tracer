"""CLI and CI gate: python -m backend.perf [files...] [--db path] --manifest perf.json [--profile baseline.json]
    [--calibration ledger.json [--update-calibration]] [--format md|json] [--strict]

Exit codes: 0 pass (or no runtime impact), 1 gate failed, 2 no sessions or bad input.
--update-calibration writes predicted-vs-measured outcomes back to the ledger.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..safety.__main__ import _read_sessions
from . import check_sessions, load_perf_manifest, load_profile, to_markdown


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.perf', description='HIL performance gate for agent sessions.')
    parser.add_argument('inputs', nargs='*', help='Session JSON files ({id, events} or lists of them)')
    parser.add_argument('--db', help='Agent Tracer SQLite database to include')
    parser.add_argument('--session', action='append', default=[], help='Only check these session IDs (repeatable)')
    parser.add_argument('--manifest', required=True, help='Perf manifest JSON (tasks, budgets, scenarios, target hardware)')
    parser.add_argument('--profile', help='Baseline HIL profile JSON (hotness and headroom)')
    parser.add_argument('--calibration', help='Calibration ledger JSON (predicted vs measured outcomes)')
    parser.add_argument('--update-calibration', action='store_true', help='Write updated outcomes back to --calibration')
    parser.add_argument('--format', choices=('md', 'json'), default='md')
    parser.add_argument('--strict', action='store_true', help='Warnings also fail the gate')
    parser.add_argument('-o', '--output', help='Write the report to a file instead of stdout')
    args = parser.parse_args(argv)
    if not args.inputs and not args.db:
        parser.error('provide session files and/or --db')
    if args.update_calibration and not args.calibration:
        parser.error('--update-calibration requires --calibration')
    try:
        manifest = load_perf_manifest(args.manifest)
        profile = load_profile(args.profile)
        cal_path = Path(args.calibration) if args.calibration else None
        calibration = json.loads(cal_path.read_text(encoding='utf-8')) if cal_path and cal_path.exists() else None
        sessions = _read_sessions(args)
    except (OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if not sessions:
        print('No sessions found.', file=sys.stderr)
        return 2
    result = check_sessions(sessions, manifest, profile=profile, calibration=calibration, strict=args.strict)
    out = to_markdown(result) if args.format == 'md' else json.dumps(result, indent=2, default=str) + '\n'
    if args.output:
        Path(args.output).write_text(out, encoding='utf-8')
        print(f"Wrote {args.format} report for {len(sessions)} session(s); verdict {result['verdict']} -> {args.output}")
    else:
        sys.stdout.write(out)
    if args.update_calibration and result.get('calibration'):
        cal_path.write_text(json.dumps(result['calibration'], indent=2) + '\n', encoding='utf-8')
    return 1 if result['verdict'] == 'fail' else 0


if __name__ == '__main__':
    raise SystemExit(main())

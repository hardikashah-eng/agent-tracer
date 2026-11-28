"""Score a diff for HIL impact and plan HIL scope, before any rig time is spent.

    python -m backend.perf.plan --diff change.diff --manifest perf.json [--profile baseline.json] [--calibration ledger.json]

Prints {impact, plan} as JSON. Agents call this (or POST /api/hil/impact) after
each candidate change to compare alternatives on cheap signals, and harnesses
record the chosen plan as a hil.plan event before submitting HIL jobs.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..safety.extract import extract
from ..safety.manifest import load_manifest
from .impact import functions_from_events, hil_plan, score_edits
from .manifest import load_perf_manifest, load_profile


def score_diff(diff: str, manifest, profile=None, calibration=None, functions: dict | None = None) -> dict:
    manifest = load_perf_manifest(manifest)
    events = [{'seq': 1, 'kind': 'file.edit', 'name': 'diff', 'payload': {'diff': diff}}]
    edits = extract(events, load_manifest()).edits
    fns = functions_from_events(events)
    for path, names in (functions or {}).items():
        fns.setdefault(path, set()).update(names)
    impact = score_edits(edits, manifest, load_profile(profile), calibration, fns)
    return {'impact': impact, 'plan': hil_plan(impact, manifest, edits)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.perf.plan', description='Predict HIL impact of a diff and plan HIL scope.')
    parser.add_argument('--diff', required=True, help='Unified diff or "*** Update File:" patch; "-" reads stdin')
    parser.add_argument('--manifest', required=True, help='Perf manifest JSON')
    parser.add_argument('--profile', help='Baseline HIL profile JSON (hotness and headroom)')
    parser.add_argument('--calibration', help='Calibration ledger JSON from earlier runs')
    args = parser.parse_args(argv)
    try:
        diff = sys.stdin.read() if args.diff == '-' else Path(args.diff).read_text(encoding='utf-8')
        calibration = json.loads(Path(args.calibration).read_text(encoding='utf-8')) if args.calibration else None
        result = score_diff(diff, args.manifest, args.profile, calibration)
    except (OSError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    sys.stdout.write(json.dumps(result, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

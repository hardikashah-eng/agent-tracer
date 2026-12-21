"""Command line: convert a Jira REST search export into a requirements baseline.

    python -m backend.safety.requirements jira-search.json --asil-field customfield_10100 -o requirements.json

The baseline code itself lives in ``backend.safety.baseline``; the names are
re-exported here so ``from backend.safety.requirements import Baseline`` keeps
working. Nothing in the package imports this module, which is what lets
``python -m`` run it without runpy's "found in sys.modules" RuntimeWarning
(see docs/design/2026-12-21-requirements-runpy-warning.md).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .baseline import DEFAULT_APPROVED, Baseline, from_jira, load_baseline

__all__ = ['DEFAULT_APPROVED', 'Baseline', 'from_jira', 'load_baseline', 'main']


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.safety.requirements',
                                     description='Convert a Jira REST search export into a requirements baseline.')
    parser.add_argument('input', help='Jira REST /search response JSON')
    parser.add_argument('--asil-field', help='Jira field holding the ASIL (e.g. customfield_10100)')
    parser.add_argument('--verified-by-field', help='Jira field listing verifying tests (comma separated)')
    parser.add_argument('-o', '--output', help='Write the baseline here instead of stdout')
    args = parser.parse_args(argv)
    baseline = from_jira(json.loads(Path(args.input).read_text(encoding='utf-8')), args.asil_field, args.verified_by_field)
    load_baseline(baseline)  # validate
    out = json.dumps(baseline, indent=2) + '\n'
    if args.output:
        Path(args.output).write_text(out, encoding='utf-8')
        print(f"Wrote {len(baseline['requirements'])} requirements to {args.output}")
    else:
        sys.stdout.write(out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

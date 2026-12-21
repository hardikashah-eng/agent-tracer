"""python -m backend.silent_failures {validate,evaluate,build}"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .dataset import DATASET_PATH, DatasetError, file_sha256, load_dataset, summarize
from .evaluate import evaluate, to_markdown
from .generate import build_runs, dumps


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m backend.silent_failures',
                                     description='Labelled silent-failure set: check it, score detectors on it, rebuild it.')
    sub = parser.add_subparsers(dest='command', required=True)
    v = sub.add_parser('validate', help='check the set against the label schema (and its pinned hash)')
    v.add_argument('--dataset', help='a JSONL set to check instead of the bundled one')
    e = sub.add_parser('evaluate', help='precision and recall of the current detectors per failure mode')
    e.add_argument('--dataset', help='a JSONL set to score instead of the bundled one')
    fmt = e.add_mutually_exclusive_group()
    fmt.add_argument('--json', action='store_true', help='print the full report as JSON')
    fmt.add_argument('--markdown', action='store_true', help='print the summary tables as Markdown')
    b = sub.add_parser('build', help='regenerate the bundled synthetic set')
    b.add_argument('--check', action='store_true', help='fail if the bundled file differs from the generator')
    b.add_argument('-o', '--output', help=f'write here instead of {DATASET_PATH.name}')
    args = parser.parse_args(argv)

    if args.command == 'build':
        data = dumps(build_runs())
        target = Path(args.output) if args.output else DATASET_PATH
        if args.check:
            if not target.exists() or target.read_bytes() != data:
                print(f'{target} is stale: run `python -m backend.silent_failures build`', file=sys.stderr)
                return 1
            print(f'{target.name} matches the generator (sha256 {file_sha256(target)})')
            return 0
        target.write_bytes(data)
        print(f'wrote {len(data)} bytes to {target} (sha256 {file_sha256(target)})')
        return 0

    try:
        runs = load_dataset(args.dataset)
    except (DatasetError, OSError) as exc:
        print(f'invalid dataset: {exc}', file=sys.stderr)
        return 1
    if args.command == 'validate':
        s = summarize(runs)
        print(f'ok: {s["runs"]} runs, {s["silent_failures"]} silent failures, {s["clean"]} clean controls, '
              f'{s["domains"]} domains')
        return 0
    report = evaluate(runs)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    elif args.markdown:
        print(to_markdown(report), end='')
    else:
        ov = report['overall']
        print(f'{report["dataset"]["runs"]} runs; flagged {ov["flagged_silent"]}/{ov["silent_runs"]} silent, '
              f'{ov["flagged_clean"]}/{ov["clean_runs"]} clean')
        for row in report['modes']:
            p = '-' if row['precision'] is None else f'{row["precision"]:.2f}'
            print(f'  {row["mode"]:26} precision {p:>4}  recall {row["recall"]:.2f}  '
                  f'({len(row["detectors"])} detector{"" if len(row["detectors"]) == 1 else "s"})')
    return 0


if __name__ == '__main__':
    sys.exit(main())

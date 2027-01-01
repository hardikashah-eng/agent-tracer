"""CLI: python -m backend.evidence {validate,schema,digest} (also `agent-tracer evidence ...`).

    python -m backend.evidence validate pack.json [more.json ...] [--format text|json]
    python -m backend.evidence schema [--print]
    python -m backend.evidence digest pack.json [-o sealed.json]

Exit codes: 0 valid, 1 at least one pack invalid, 2 unreadable input or a schema that fails its pin.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .pack import (
    SCHEMA_PATH,
    SCHEMA_SHA256,
    SCHEMA_VERSION,
    PackError,
    load_pack,
    load_schema,
    pack_digest,
    validate_pack,
    with_digest,
)


def _validate(args) -> int:
    try:
        schema = load_schema()
    except PackError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    results, code = [], 0
    for path in args.packs:
        try:
            errors = validate_pack(load_pack(path), schema)
        except PackError as exc:
            results.append({'path': path, 'valid': False, 'readable': False, 'errors': [str(exc)]})
            code = 2
            continue
        results.append({'path': path, 'valid': not errors, 'readable': True, 'errors': errors})
        if errors and code == 0:
            code = 1
        if args.checks and not errors:  # TRC-27: judge the change only once the record is well formed
            from .checks import failed, run_checks
            results[-1]['checks'] = run_checks(load_pack(path))
            if failed(results[-1]['checks']) and code == 0:
                code = 1
    if args.format == 'json':
        print(json.dumps({'schema_version': SCHEMA_VERSION, 'schema_sha256': SCHEMA_SHA256, 'results': results},
                         indent=2))
    else:
        for r in results:
            if r['valid']:
                print(f"{r['path']}: valid (evidence pack schema {SCHEMA_VERSION})")
                if 'checks' in r:
                    from .checks import format_checks
                    print('\n'.join(format_checks(r['checks'])))
            else:
                label = 'unreadable' if not r['readable'] else f"invalid, {len(r['errors'])} problem(s)"
                print(f"{r['path']}: {label}")
                for e in r['errors']:
                    print(f'  {e}')
    return code


def _schema(args) -> int:
    try:
        schema = load_schema()
    except PackError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if args.print:
        print(json.dumps(schema, indent=2))
    else:
        print(f'evidence pack schema {SCHEMA_VERSION}\npath: {SCHEMA_PATH}\nsha256: {SCHEMA_SHA256}')
    return 0


def _digest(args) -> int:
    try:
        pack = load_pack(args.pack)
        digest = pack_digest(pack)
    except (PackError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if args.output:
        sealed = json.dumps(with_digest(pack), indent=2, ensure_ascii=False) + '\n'
        try:  # a missing folder or a directory for -o is a usage error (2), not an invalid pack (1)
            Path(args.output).write_text(sealed, encoding='utf-8')
        except OSError as exc:
            print(f'error: cannot write {args.output}: {exc.strerror or exc}', file=sys.stderr)
            return 2
    print(digest)
    return 0


def build_parser(prog: str = 'python -m backend.evidence') -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description='Validate and digest Agent Tracer evidence packs.')
    sub = parser.add_subparsers(dest='action', required=True)
    v = sub.add_parser('validate', help='check packs against schema v0 and its consistency rules')
    v.add_argument('packs', nargs='+', metavar='PACK', help='evidence pack JSON file(s)')
    v.add_argument('--format', choices=('text', 'json'), default='text')
    v.add_argument('--checks', action='store_true',
                   help='also run TRACE, TESTS-AFTER-LAST-EDIT and TEST-TAMPER on valid packs; a failed check exits 1')
    s = sub.add_parser('schema', help='show the pinned schema version, path and SHA-256')
    s.add_argument('--print', action='store_true', help='print the schema itself')
    d = sub.add_parser('digest', help='print the content SHA-256 used in integrity.content_sha256')
    d.add_argument('pack', metavar='PACK')
    d.add_argument('-o', '--output', help='also write the pack with integrity filled in to this file')
    return parser


def main(argv=None, prog: str = 'python -m backend.evidence') -> int:
    args = build_parser(prog).parse_args(argv)
    return {'validate': _validate, 'schema': _schema, 'digest': _digest}[args.action](args)


if __name__ == '__main__':
    raise SystemExit(main())

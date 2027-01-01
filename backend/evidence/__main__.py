"""CLI: python -m backend.evidence {validate,schema,digest,hook,build,replay,install-hooks}.

Also reachable as `agent-tracer evidence ...`.

    python -m backend.evidence validate pack.json [more.json ...] [--format text|json]
    python -m backend.evidence schema [--print]
    python -m backend.evidence digest pack.json [-o sealed.json]
    python -m backend.evidence install-hooks              # print the Claude Code settings.json hooks
    python -m backend.evidence hook < event.json          # the hook command Claude Code runs
    python -m backend.evidence build SESSION_LOG -o pack.json
    python -m backend.evidence replay SESSION_LOG [--pack pack.json] [--root DIR]

Exit codes: 0 valid, 1 at least one pack invalid, 2 unreadable input or a schema that fails its pin.
`hook` always exits 0 so it can never block or fail a Claude Code session.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .builder import build_from_log, compile_patterns, git_info, replay_log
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
    if args.format == 'json':
        print(json.dumps({'schema_version': SCHEMA_VERSION, 'schema_sha256': SCHEMA_SHA256, 'results': results},
                         indent=2))
    else:
        for r in results:
            if r['valid']:
                print(f"{r['path']}: valid (evidence pack schema {SCHEMA_VERSION})")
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


def _hook(args) -> int:
    from .recorder import run_hook
    return run_hook(log_dir=args.log_dir, with_content=args.with_content)


def _install_hooks(args) -> int:
    from .recorder import hook_settings
    command = args.command
    if args.with_content:
        command += ' --with-content'
    if args.log_dir:
        command += f" --log-dir '{args.log_dir}'"
    print(json.dumps(hook_settings(command, args.timeout), indent=2))
    print('Merge this "hooks" block into .claude/settings.local.json (just you) or .claude/settings.json '
          '(the team); this command writes nothing. Session logs go to '
          f'{args.log_dir or "~/.agent-tracer/evidence/claude-code/"}<session id>.jsonl', file=sys.stderr)
    return 0


def _repo_details(args, records_cwd):
    repo_dir = args.repo_dir or records_cwd
    info = git_info(repo_dir) if repo_dir and Path(repo_dir).is_dir() else {}
    return {'repository': args.repository or info.get('repository'),
            'head_commit': args.head_commit or info.get('head_commit'),
            'branch': args.branch or info.get('branch'), 'base_commit': args.base_commit, 'title': args.title}


def _build(args) -> int:
    from .builder import load_log
    try:
        records, _, _ = load_log(args.log)
        cwd = next((r['cwd'] for r in records if isinstance(r.get('cwd'), str) and r['cwd']), None)
        details = _repo_details(args, cwd)
        missing = [k for k in ('repository', 'head_commit') if not details[k]]
        if missing:
            print(f"error: no {' or '.join(missing)}: run inside the repository, pass --repo-dir, "
                  'or give --repository and --head-commit', file=sys.stderr)
            return 2
        patterns = compile_patterns(args.test_pattern, defaults=not args.no_default_test_patterns)
        pack = build_from_log(args.log, test_patterns=patterns, include_content=args.include_content,
                              created_at=args.created_at, **{k: v for k, v in details.items() if v is not None})
    except (PackError, re.error) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    errors = validate_pack(pack, load_schema())
    text = json.dumps(pack, indent=2, ensure_ascii=False) + '\n'
    if args.output:
        Path(args.output).write_text(text, encoding='utf-8')
    else:
        sys.stdout.write(text)
    traj = pack['trajectory']
    check = pack['checks'][0]
    print(f"{len(traj['prompts'])} prompt(s), {len(traj['tool_calls'])} tool call(s), {len(traj['edits'])} edit(s), "
          f"{len(pack['verification'])} test run(s); {check['id']}: {check['status']}", file=sys.stderr)
    for e in errors:
        print(f'  invalid: {e}', file=sys.stderr)
    return 1 if errors else 0


def _replay(args) -> int:
    try:
        pack = load_pack(args.pack) if args.pack else None
        result = replay_log(args.log, root=args.root, pack=pack)
    except PackError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    content = result.get('content') or []
    failed = result.get('pack_order_matches') is False or any(c['result'] == 'mismatch' for c in content)
    if args.format == 'json':
        print(json.dumps(result, indent=2))
        return 1 if failed else 0
    for o in result['order']:
        print(f"seq {o['seq']:>4}  {o['operation']:<6}  {o['tool']:<12} {o['path']}  ({o['call_id']})")
    for b in result['chain_breaks']:
        print(f"warning: {b['path']} changed outside a recorded edit between seq {b['previous_seq']} and {b['seq']}")
    if 'pack_order_matches' in result:
        print('pack edit order: ' + ('matches the log' if result['pack_order_matches'] else 'DIFFERS from the log'))
    for c in content:
        print(f"replay seq {c['seq']} {c['path']}: {c['result']}" + (f" ({c['reason']})" if c.get('reason') else ''))
    return 1 if failed else 0


def build_parser(prog: str = 'python -m backend.evidence') -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description='Record, build, validate and digest Agent Tracer evidence packs.')
    sub = parser.add_subparsers(dest='action', required=True)
    v = sub.add_parser('validate', help='check packs against schema v0 and its consistency rules')
    v.add_argument('packs', nargs='+', metavar='PACK', help='evidence pack JSON file(s)')
    v.add_argument('--format', choices=('text', 'json'), default='text')
    s = sub.add_parser('schema', help='show the pinned schema version, path and SHA-256')
    s.add_argument('--print', action='store_true', help='print the schema itself')
    d = sub.add_parser('digest', help='print the content SHA-256 used in integrity.content_sha256')
    d.add_argument('pack', metavar='PACK')
    d.add_argument('-o', '--output', help='also write the pack with integrity filled in to this file')
    h = sub.add_parser('hook', help='Claude Code hook: append the event on stdin to the session log (always exit 0)')
    _hook_options(h)
    i = sub.add_parser('install-hooks', help='print the settings.json hooks that record a Claude Code session')
    i.add_argument('--command', default='agent-tracer evidence hook',
                   help='hook command (default: agent-tracer evidence hook)')
    i.add_argument('--timeout', type=int, default=10, help='per-hook timeout in seconds (default 10)')
    _hook_options(i)
    b = sub.add_parser('build', help='build an evidence pack from a recorded Claude Code session log')
    b.add_argument('log', metavar='SESSION_LOG')
    b.add_argument('-o', '--output', help='write the pack here (default: stdout)')
    b.add_argument('--repo-dir', help='git checkout for repository, head commit and branch (default: session cwd)')
    b.add_argument('--repository', help='repository name or URL')
    b.add_argument('--head-commit', help='full commit ID the pack describes')
    b.add_argument('--base-commit', help='full commit ID the session started from')
    b.add_argument('--branch')
    b.add_argument('--title', help='change title')
    b.add_argument('--test-pattern', action='append', default=[], metavar='REGEX',
                   help='extra regex for test commands, searched anywhere in a Bash command (repeatable)')
    b.add_argument('--no-default-test-patterns', action='store_true', help='use only --test-pattern')
    b.add_argument('--include-content', action='store_true',
                   help='copy recorded prompt and hunk text into the pack (only present if the hook used --with-content)')
    b.add_argument('--created-at', help='RFC 3339 time for created_at (default: now), for reproducible packs')
    r = sub.add_parser('replay', help='re-derive the edit order from a session log and check a pack and the files')
    r.add_argument('log', metavar='SESSION_LOG')
    r.add_argument('--pack', help='check that this pack lists the same edits in the same order')
    r.add_argument('--root', help='checkout at the starting state; re-apply recorded edits in memory and compare hashes')
    r.add_argument('--format', choices=('text', 'json'), default='text')
    return parser


def _hook_options(parser):
    parser.add_argument('--log-dir', help='session log directory (default ~/.agent-tracer/evidence/claude-code)')
    parser.add_argument('--with-content', action='store_true',
                        help='also keep prompt and edit text, secrets masked (default: hashes and paths only)')


def _hook_main(argv) -> int:
    """`hook` never exits non-zero, even on a bad option: Claude Code would show it as a failed hook."""
    parser = argparse.ArgumentParser(add_help=False)
    _hook_options(parser)
    try:
        args, unknown = parser.parse_known_args(argv)
    except SystemExit:
        args, unknown = argparse.Namespace(log_dir=None, with_content=False), argv
    if unknown:
        print(f'agent-tracer evidence hook: ignoring {" ".join(unknown)}', file=sys.stderr)
    return _hook(args)


def main(argv=None, prog: str = 'python -m backend.evidence') -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ['hook'] and not {'-h', '--help'} & set(argv[1:]):
        return _hook_main(argv[1:])
    args = build_parser(prog).parse_args(argv)
    return {'validate': _validate, 'schema': _schema, 'digest': _digest, 'hook': _hook, 'build': _build,
            'replay': _replay, 'install-hooks': _install_hooks}[args.action](args)


if __name__ == '__main__':
    raise SystemExit(main())

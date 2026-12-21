"""CLI: python -m backend.importers [PATH ...] [--cursor-ide] [--since DAYS] [--limit N] [--dry-run] [--json]"""
import argparse
import json
import sys

from . import cursor, default_paths, import_paths


def main(argv=None, tracer=None):
    parser = argparse.ArgumentParser(
        prog='python -m backend.importers',
        description='Import Claude Code, Codex CLI, Gemini CLI and Cursor session logs into agent-tracer.')
    parser.add_argument('paths', nargs='*',
                        help='log files or directories (default: ~/.claude/projects, ~/.codex/sessions, ~/.gemini/tmp)')
    parser.add_argument('--cursor-ide', action='store_true',
                        help="also read Cursor's chat history from its state.vscdb (undocumented store, opened read-only)")
    parser.add_argument('--since', type=float, default=None, help='only files modified in the last N days')
    parser.add_argument('--limit', type=int, default=None, help='import at most N sessions')
    parser.add_argument('--dry-run', action='store_true', help='parse and report without storing')
    parser.add_argument('--json', action='store_true', help='print a JSON summary')
    args = parser.parse_args(argv)
    paths = list(args.paths) or default_paths()
    if args.cursor_ide:
        paths += [p for p in cursor.default_db_paths() if p.exists()]
    if not paths:
        print('No logs found: pass a path, or check ~/.claude/projects, ~/.codex/sessions and ~/.gemini/tmp',
              file=sys.stderr)
        return 1
    if tracer is None:
        from ..tracer import tracer
    stats = import_paths(paths, tracer, since=args.since, limit=args.limit, dry_run=args.dry_run)
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        verb = 'would import' if args.dry_run else 'imported'
        print(f"{verb} {stats['imported']} sessions ({stats['unchanged']} unchanged, "
              f"{stats['empty']} without activity, {stats['failed']} unreadable)")
        if stats['unsupported']:
            print(f"  skipped {stats['unsupported']} Cursor chats in an unknown storage format "
                  f"(set {cursor.ANY_SCHEMA_ENV}=1 to try them anyway)")
        for s in stats['sessions'][:20]:
            print(f"  {s['source']:<17} {s['events']:>5} events  {s['status']:<11} {s['title'][:60]}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

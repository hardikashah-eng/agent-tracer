"""Record an agent's model and tool calls, then replay them offline.

    agent-tracer record [--run-id ID] -- python my_agent.py --its-args
    agent-tracer replay RUN_ID [--miss fail|passthrough|stub] [--report out.json] -- python my_agent.py
    agent-tracer cassette show RUN_ID|PATH
    agent-tracer cassette from-trace SESSION_ID [--db PATH]     # tool-only cassette from a captured trace

Cassettes live in ~/.agent-tracer/cassettes (AGENT_TRACER_CASSETTES or --dir to change). The
command after `--` must start a Python 3.10+ program; the OpenAI and Anthropic SDKs and any
function decorated with backend.cassette.tool are recorded and replayed. See docs/REPLAY.md.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import _bootstrap as boot
from .core import MISS_POLICIES, Cassette, new_run_id, resolve

DIVERGED_EXIT = 3


def _split(argv):
    argv = list(argv)
    if '--' in argv:
        i = argv.index('--')
        return argv[:i], argv[i + 1:]
    return argv, []


def build_parser(prog='agent-tracer'):
    parser = argparse.ArgumentParser(prog=prog, description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    rec = sub.add_parser('record', help='run a command and record its model and tool calls',
                         usage=f'{prog} record [options] -- COMMAND [ARGS...]')
    rec.add_argument('--run-id', help='cassette name (default: date, time and a random suffix)')
    rec.add_argument('--dir', help='cassette directory (default ~/.agent-tracer/cassettes)')
    rec.add_argument('--redact', choices=('off', 'secrets', 'strict'),
                     help='redaction mode (default AGENT_TRACER_REDACT or secrets)')
    rec.add_argument('--no-requests', action='store_true', help='store request fingerprints and shape only, not prompts')
    rec.add_argument('--trace', action='store_true', help='also send the run to the agent-tracer server '
                                                          '(AGENT_TRACER_URL, AGENT_TRACER_INGEST_TOKEN)')
    rec.add_argument('--force', action='store_true', help='overwrite an existing cassette')
    rep = sub.add_parser('replay', help='run a command with recorded responses instead of live calls',
                         usage=f'{prog} replay RUN_ID [options] -- COMMAND [ARGS...]')
    rep.add_argument('ref', metavar='RUN_ID', help='run ID or cassette path')
    rep.add_argument('--dir', help='cassette directory (default ~/.agent-tracer/cassettes)')
    rep.add_argument('--miss', choices=MISS_POLICIES, default='fail',
                     help='when a call is not in the cassette: fail (default), passthrough to the live call, or stub')
    rep.add_argument('--allow-network', action='store_true', help='do not block non-loopback network access')
    rep.add_argument('--report', help='write the divergence report (JSON) here')
    rep.add_argument('--json', action='store_true', help='print the report as JSON on stdout')
    rep.add_argument('--fail-on-divergence', action='store_true',
                     help=f'exit {DIVERGED_EXIT} when the replay diverged from the recording')
    rep.add_argument('--trace', action='store_true', help='also send the replayed run to the agent-tracer server')
    cas = sub.add_parser('cassette', help='inspect cassettes or build one from a trace')
    cas_sub = cas.add_subparsers(dest='action', required=True)
    show = cas_sub.add_parser('show', help='list the recorded calls')
    show.add_argument('ref', metavar='RUN_ID')
    show.add_argument('--dir')
    show.add_argument('--json', action='store_true')
    ft = cas_sub.add_parser('from-trace', help='tool-only cassette from a captured trace (tool arguments and results)')
    ft.add_argument('session', metavar='SESSION_ID')
    ft.add_argument('--db', help='trace store (default AGENT_TRACER_DB or ~/.agent-tracer/agent-tracer.sqlite3)')
    ft.add_argument('--run-id', help='cassette name (default: the session ID)')
    ft.add_argument('--dir')
    return parser


def _child_env(directory, settings):
    env = os.environ.copy()
    for key in boot.VARIABLES:
        env.pop(key, None)
    env.update({k: v for k, v in settings.items() if v is not None})
    env[boot.CLAIM] = str(Path(directory) / 'claimed')
    env['PYTHONPATH'] = os.pathsep.join([str(directory)] + ([env['PYTHONPATH']] if env.get('PYTHONPATH') else []))
    return env


def skips_site(command):
    """True when the command starts Python with -I, -S or -E, which skip the start-up hook."""
    name = Path(command[0]).name.lower() if command else ''
    if not (name.startswith('python') or name in ('py', 'py.exe')):
        return False
    for arg in command[1:]:
        if not arg.startswith('-') or arg in ('-c', '-m') or arg.startswith('--'):
            return False
        if any(flag in arg[1:] for flag in 'ISE') and not arg.startswith(('-W', '-X')):
            return True
    return False


def _run(command, settings, runner):
    if skips_site(command):
        raise SystemExit(f'agent-tracer: {settings[boot.MODE]} needs Python\'s start-up hook; '
                         'drop -I, -S and -E from the python command')
    directory = tempfile.mkdtemp(prefix='agent-tracer-cassette-')
    if settings[boot.MODE] == 'replay':
        settings = dict(settings, **{boot.REPORT: str(Path(directory) / 'report.json')})
    try:
        boot.write_sitecustomize(directory)
        try:
            code = runner(command, env=_child_env(directory, settings))
        except FileNotFoundError as exc:
            raise SystemExit(f'agent-tracer: cannot start {command[0]!r}: {exc}') from exc
        started = Path(directory, 'claimed').exists()
        report = Path(directory, 'report.json')
        data = json.loads(report.read_text()) if report.is_file() else None
        return code, started, data
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def record_command(args, command, runner):
    run_id = args.run_id or new_run_id()
    path = resolve(run_id, args.dir)
    if path.exists() and not args.force:
        raise SystemExit(f'agent-tracer: {path} exists; pass --force to record over it')
    code, started, _ = _run(command, {boot.MODE: 'record', boot.PATH: str(path), boot.RUN_ID: run_id,
                                      boot.REDACT: args.redact, boot.STORE_REQUESTS: '0' if args.no_requests else '1',
                                      boot.TRACE: '1' if args.trace else None}, runner)
    if not started or not path.is_file():
        print('agent-tracer: nothing was recorded: the command did not start Python 3.10+ with site enabled '
              '(python -S and -I skip it)', file=sys.stderr)
        return code or 1
    cassette = Cassette.load(path)
    models = sum(e['type'] == 'model' for e in cassette.entries)
    print(f'agent-tracer: recorded {models} model and {len(cassette.entries) - models} tool calls to {path}\n'
          f'  replay offline: agent-tracer replay {run_id} -- {" ".join(command)}', file=sys.stderr)
    return code


def summarize(report):
    lines = [f'agent-tracer: replayed {report["requests"]} calls from {report["run_id"]}: '
             f'{report["matched"]["exact"]} exact, {report["matched"]["position"]} by position, '
             f'{report["misses"]} missed ({report["miss_policy"]}), {report["external_calls"]} live, '
             f'{report["unused_entries"]} recorded calls not made']
    lines.append('  same tool sequence as the recording' if report['same_tool_sequence'] else
                 f'  tool sequence changed: recorded {report["recorded_tool_sequence"]}, '
                 f'replayed {report["tool_sequence"]}')
    for d in report['divergences'][:10]:
        where = f'{d.get("type", "")} {d.get("name", "")} at {d.get("span_path", "")}#{d.get("position", "")}'.strip()
        detail = ''
        if d.get('differences'):
            first = d['differences'][0]
            detail = f': {first["path"]} was {first["recorded"]!r}, now {first["replayed"]!r}'
        elif d['kind'] == 'network_blocked':
            where = d.get('address', '')
        lines.append(f'  - {d["kind"]} {where}{detail}')
    if len(report['divergences']) > 10:
        lines.append(f'  ... {len(report["divergences"]) - 10} more in the JSON report')
    if report['identical']:
        lines.append('  no divergences')
    return '\n'.join(lines)


def replay_command(args, command, runner):
    path = resolve(args.ref, args.dir)
    if not path.is_file():
        raise SystemExit(f'agent-tracer: no cassette at {path}; record one with `agent-tracer record`')
    cassette = Cassette.load(path)  # validate before running anything
    code, started, report = _run(command, {boot.MODE: 'replay', boot.PATH: str(path.resolve()),
                                           boot.RUN_ID: cassette.run_id, boot.MISS: args.miss,
                                           boot.NETWORK: '1' if args.allow_network else '0',
                                           boot.TRACE: '1' if args.trace else None}, runner)
    if not started or report is None:
        print('agent-tracer: the replay did not start: the command must run Python 3.10+ with site enabled '
              '(python -S and -I skip it)', file=sys.stderr)
        return code or boot.REFUSED_EXIT
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(summarize(report), file=sys.stderr)
    if args.json:
        print(json.dumps(report, indent=2))
    if code == 0 and args.fail_on_divergence and not report['identical']:
        return DIVERGED_EXIT
    return code


def show_command(args):
    cassette = Cassette.load(resolve(args.ref, args.dir))
    if args.json:
        print(json.dumps(cassette.to_dict(), indent=2))
        return 0
    print(f'{cassette.run_id}: {len(cassette.entries)} calls, redaction {cassette.meta.get("redaction")}')
    for e in cassette.entries:
        flag = ' error' if e.get('error') else (' stream' if e.get('stream') else '')
        print(f'  {e["index"]:>4} {e["type"]:<5} {e["span_path"]}#{e.get("position", 0)}{flag}  {e["fingerprint"][:19]}')
    return 0


def from_trace_command(args):
    from ..cli import default_home
    db = args.db or os.environ.get('AGENT_TRACER_DB') or str(default_home() / 'agent-tracer.sqlite3')
    os.environ['AGENT_TRACER_DB'] = db
    from ..tracer import tracer
    session = tracer.get(args.session)
    if session is None:
        raise SystemExit(f'agent-tracer: no session {args.session} in {db}')
    try:
        cassette = Cassette.from_trace(session, args.run_id)
    except ValueError as exc:
        raise SystemExit(f'agent-tracer: cannot build a cassette from this trace: {exc}') from exc
    path = cassette.save(resolve(cassette.run_id, args.dir))
    print(f'agent-tracer: {len(cassette.entries)} tool calls from session {session.id} to {path}', file=sys.stderr)
    return 0


def main(argv=None, *, prog='python -m backend.cassette', runner=subprocess.call):
    argv = sys.argv[1:] if argv is None else list(argv)
    options, command = _split(argv)
    args = build_parser(prog).parse_args(options)
    if args.command in ('record', 'replay') and not command:
        raise SystemExit(f'{prog} {args.command}: give the command to run after --, e.g. -- python my_agent.py')
    if args.command == 'record':
        return record_command(args, command, runner)
    if args.command == 'replay':
        return replay_command(args, command, runner)
    if args.action == 'show':
        return show_command(args)
    return from_trace_command(args)


if __name__ == '__main__':
    raise SystemExit(main())

"""Run a Python agent with the OpenAI and Anthropic SDKs traced, without editing it.

    export AGENT_TRACER_INGEST_TOKEN=...            # same token as the server
    python -m backend.instrument my_agent.py --its-own-flags
    python -m backend.instrument -m my_package.agent --its-own-flags

Events go to the running agent-tracer server (AGENT_TRACER_URL, default http://127.0.0.1:8000)
through the token-protected external API, as one session per run.
"""
import argparse
import os
import runpy
import sys
import urllib.error

from . import TelemetrySink, autoinstrument


class _Safe:
    """Lifecycle events are best effort: a lost event must not change the script's outcome."""

    def __init__(self, sink):
        self.sink = sink

    def emit(self, *args):
        try:
            self.sink.emit(*args)
        except Exception as exc:
            print(f'agent-tracer: could not record {args[0]}: {exc}', file=sys.stderr)


def build_parser():
    parser = argparse.ArgumentParser(prog='python -m backend.instrument', description=__doc__.splitlines()[0])
    parser.add_argument('--url', default=os.environ.get('AGENT_TRACER_URL', 'http://127.0.0.1:8000'))
    parser.add_argument('--capture-content', action='store_true', help='also record prompts and completions')
    # Like `python -m`: everything after the module name belongs to the module, flags included.
    parser.add_argument('-m', dest='module', nargs=argparse.REMAINDER,
                        help='run a module instead of a script; the rest of the command line is its arguments')
    parser.add_argument('target', nargs='?', help='script to run')
    parser.add_argument('args', nargs=argparse.REMAINDER, help='arguments passed to the script')
    return parser


def _split_attached_module(argv):
    """Spell an attached ``-mNAME`` (which ``python -mNAME`` accepts) as ``-m NAME``.

    Only runner options can precede it; the first other word is the script path, after which
    every word is the script's own.
    """
    argv = list(argv)
    i = 0
    while i < len(argv):
        word = argv[i]
        if word == '--' or not word.startswith('-'):
            break
        if word.startswith('-m') and len(word) > 2:
            return [*argv[:i], '-m', word[2:], *argv[i + 1:]]
        i += 2 if len(word) > 2 and '--url'.startswith(word) else 1  # --url (or a prefix) takes a value
    return argv


def main(argv=None, *, client_factory=None, run_path=runpy.run_path, run_module=runpy.run_module):
    args = build_parser().parse_args(_split_attached_module(sys.argv[1:] if argv is None else argv))
    if args.module is not None:
        if not args.module or args.target:
            raise SystemExit('give a script path or -m module')
        args.module, args.args = args.module[0], args.module[1:]
    if bool(args.module) == bool(args.target):
        raise SystemExit('give a script path or -m module')
    token = os.environ.get('AGENT_TRACER_INGEST_TOKEN')
    if client_factory is None:
        if not token:
            raise SystemExit('Set AGENT_TRACER_INGEST_TOKEN to the token the agent-tracer server was started with')
        from ..external_client import TelemetryClient
        client_factory = lambda: TelemetryClient(args.url, token)  # noqa: E731
    client = client_factory()
    label = args.module or os.path.basename(args.target)
    try:
        client.connect({'source': 'autoinstrument', 'entrypoint': label})
    except urllib.error.HTTPError as exc:  # an OSError too, but the server did answer
        raise SystemExit(_rejected_message(args.url, exc)) from exc
    except OSError as exc:
        raise SystemExit(f'agent-tracer: cannot reach the server at {args.url} ({exc}); start it with `agent-tracer serve` '
                         'or uvicorn, with the same AGENT_TRACER_INGEST_TOKEN') from exc
    sink = _Safe(TelemetrySink(client))
    patched = autoinstrument(telemetry=client, capture_content=args.capture_content)
    print(f'agent-tracer: tracing {", ".join(patched) or "nothing (no OpenAI or Anthropic SDK installed)"}', file=sys.stderr)
    sink.emit('agent.start', label, {'source': 'autoinstrument', 'patched': patched}, None)
    sys.argv = [args.module or args.target, *args.args]
    try:
        if args.module:
            run_module(args.module, run_name='__main__', alter_sys=True)
        else:
            sys.path.insert(0, os.path.dirname(os.path.abspath(args.target)))
            run_path(args.target, run_name='__main__')
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        sink.emit('agent.completed' if code == 0 else 'agent.failed', label, {'exit_code': code}, None)
        raise
    except BaseException as exc:
        sink.emit('agent.failed', label, {'error': str(exc)[:500], 'error_type': type(exc).__name__}, None)
        raise
    sink.emit('agent.completed', label, {'exit_code': 0}, None)
    return 0


def _rejected_message(url, exc):
    """The server is up but refused the session: say why instead of telling the user to start it."""
    if exc.code in (401, 403):
        return (f'agent-tracer: the server at {url} rejected the ingest token (HTTP {exc.code}); start the server '
                'and this run with the same AGENT_TRACER_INGEST_TOKEN')
    return (f'agent-tracer: the server at {url} answered HTTP {exc.code} {exc.reason} when opening a session; '
            'check that --url / AGENT_TRACER_URL points at the agent-tracer server')


if __name__ == '__main__':
    raise SystemExit(main())

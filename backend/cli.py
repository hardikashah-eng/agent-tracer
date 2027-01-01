"""`agent-tracer` command: one process that serves the API, the WebSocket and the built UI.

    agent-tracer open            # start on 127.0.0.1, open the browser
    agent-tracer serve           # same, without opening a browser
    agent-tracer evidence validate pack.json   # check an evidence pack (docs/evidence-pack.md)
    agent-tracer --version

The server has no authentication, so it binds to loopback unless --allow-remote is given.
"""
import argparse
import errno
import ipaddress
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

DEFAULT_PORT = 8000
PORT_SEARCH = 20


def version():
    try:
        from importlib.metadata import PackageNotFoundError, version as dist_version
        return dist_version('agent-tracer')
    except PackageNotFoundError:
        return '2.0.0.dev0+source'


def default_home(env=None):
    env = os.environ if env is None else env
    return Path(env.get('AGENT_TRACER_HOME') or Path.home() / '.agent-tracer').expanduser()


def is_loopback(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# bind() errors that mean "this port is taken, try another". Windows reports a port held exclusively by
# another program, or inside a reserved (excluded) range, as WSAEACCES rather than WSAEADDRINUSE.
PORT_TAKEN = {errno.EADDRINUSE} | ({getattr(errno, 'WSAEADDRINUSE', 10048), getattr(errno, 'WSAEACCES', 10013)}
                                  if sys.platform == 'win32' else set())
BIND_HINTS = {
    errno.EACCES: 'ports below 1024 usually need administrator rights; pick another with --port',
    errno.EADDRNOTAVAIL: 'is {host} an address of this machine?',
}


def port_free(host, port):
    """True if `port` on `host` can be bound, False if it is taken. Any other bind error (an unresolvable
    --host, an address this machine does not have, no permission for the port) is not "in use": it exits
    with the real reason, so the default search does not report "no free port" for a bad host."""
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError as exc:
            if exc.errno in PORT_TAKEN:
                return False
            if isinstance(exc, socket.gaierror):
                raise SystemExit(f'agent-tracer: cannot resolve --host {host}: {exc.strerror or exc}') from exc
            hint = BIND_HINTS.get(exc.errno)
            raise SystemExit(f'agent-tracer: cannot bind {host} port {port}: {exc.strerror or exc}'
                             + (f' ({hint.format(host=host)})' if hint else '')) from exc
    return True


def choose_port(host, requested, free=port_free):
    """Use the requested port; with the default, step to the next free one."""
    if requested is not None:
        # bind() rejects ports outside 0-65535 with OverflowError (a traceback, not an answer), and port 0
        # lets the OS pick a random port, so the printed and opened URL would say :0 and lead nowhere.
        if not 1 <= requested <= 65535:
            raise SystemExit(f'agent-tracer: --port must be between 1 and 65535 (got {requested})')
        if not free(host, requested):
            raise SystemExit(f'agent-tracer: port {requested} on {host} is in use; pick another with --port')
        return requested
    for port in range(DEFAULT_PORT, DEFAULT_PORT + PORT_SEARCH):
        if free(host, port):
            return port
    raise SystemExit(f'agent-tracer: no free port in {DEFAULT_PORT}-{DEFAULT_PORT + PORT_SEARCH - 1}; use --port')


def server_url(host, port):
    """The URL to print and open: loopback and wildcard binds as localhost, IPv6 literals in brackets."""
    if host in ('127.0.0.1', '0.0.0.0', '::', 'localhost'):
        url_host = 'localhost'
    elif ':' in host:
        # RFC 3986: an IPv6 literal goes in brackets, and a zone ID's % is written %25 (RFC 6874).
        url_host = '[' + host.replace('%', '%25') + ']'
    else:
        url_host = host
    return f'http://{url_host}:{port}/'


def wait_then_open(url, host, port, *, opener=webbrowser.open, timeout=15.0, connect=socket.create_connection):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with connect((host, port), timeout=0.5):
                opener(url)
                return True
        except OSError:
            time.sleep(0.1)
    return False


def build_parser():
    parser = argparse.ArgumentParser(prog='agent-tracer', description='Live debugger and trace analyzer for AI agents.')
    parser.add_argument('--version', action='version', version=f'%(prog)s {version()}')
    sub = parser.add_subparsers(dest='command', required=True)
    # Listed for --help only; main() hands these to backend.cassette (docs/REPLAY.md).
    for name, help_text in (('record', 'run an agent and record its model and tool calls (`record -- python agent.py`)'),
                            ('replay', 'run an agent offline on a recording (`replay RUN_ID -- python agent.py`)'),
                            ('cassette', 'show a recording, or build one from a captured trace')):
        sub.add_parser(name, help=help_text, add_help=False)
    for name, help_text in (('open', 'start the server and open the UI in a browser'),
                            ('serve', 'start the server without opening a browser')):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument('--host', default='127.0.0.1', help='bind address (default 127.0.0.1)')
        cmd.add_argument('--port', type=int, default=None, help=f'port (default {DEFAULT_PORT}, or the next free one)')
        cmd.add_argument('--db', default=None, help='SQLite trace store (default ~/.agent-tracer/agent-tracer.sqlite3)')
        cmd.add_argument('--allow-remote', action='store_true',
                         help='allow a non-loopback --host; the server has no authentication')
        if name == 'open':
            cmd.add_argument('--no-browser', action='store_true', help='do not open a browser')
    # Listed for --help only; main() hands everything after `evidence` to backend.evidence.
    sub.add_parser('evidence', help='validate and digest evidence packs (see `agent-tracer evidence --help`)',
                   add_help=False)
    return parser


def configure_environment(args, env=None):
    """Point the trace store at a per-user location before backend.tracer is imported."""
    env = os.environ if env is None else env
    if args.db:
        env['AGENT_TRACER_DB'] = str(Path(args.db).expanduser())
    elif 'AGENT_TRACER_DB' not in env:
        home = default_home(env)
        env['AGENT_TRACER_DB'] = str(home / 'agent-tracer.sqlite3')
    if env['AGENT_TRACER_DB'] != ':memory:':
        Path(env['AGENT_TRACER_DB']).parent.mkdir(parents=True, exist_ok=True)
    return env['AGENT_TRACER_DB']


def main(argv=None, *, run=None, opener=webbrowser.open, free=port_free, env=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ['evidence']:
        from .evidence.__main__ import main as evidence_main
        return evidence_main(argv[1:], prog='agent-tracer evidence')
    if argv[:1] in (['record'], ['replay'], ['cassette']):
        from .cassette.__main__ import main as cassette_main
        return cassette_main(argv, prog='agent-tracer')
    args = build_parser().parse_args(argv)
    if not is_loopback(args.host) and not args.allow_remote:
        raise SystemExit('agent-tracer: the server has no authentication; '
                         'bind to 127.0.0.1 or pass --allow-remote on a trusted network')
    db = configure_environment(args, env)
    port = choose_port(args.host, args.port, free)
    from .ui_assets import find_ui_dir
    ui = find_ui_dir(env)
    url = server_url(args.host, port)
    print(f'agent-tracer {version()} on {url}', file=sys.stderr)
    print(f'  traces: {db}', file=sys.stderr)
    if ui is None:
        print('  UI not bundled: install from a release wheel, or run `python tools/bundle_ui.py` in a checkout. '
              f'API docs: {url}docs', file=sys.stderr)
    if args.command == 'open' and not args.no_browser:
        threading.Thread(target=wait_then_open, args=(url, args.host if args.host not in ('0.0.0.0', '::') else '127.0.0.1', port),
                         kwargs={'opener': opener}, daemon=True).start()
    if run is None:
        import uvicorn
        run = uvicorn.run
    run('backend.main:app', host=args.host, port=port, log_level='warning')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

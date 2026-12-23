"""Start recording or replaying inside a child Python process (used by `agent-tracer record|replay`).

The CLI writes a one-off `sitecustomize.py` into a private temporary directory and puts it
first on PYTHONPATH; Python imports it at start-up and calls activate_from_env(). Only the
first Python process of the command activates (a claim file decides); the variables are then
removed from its environment, so subprocesses the agent starts run untouched. A second Python
process started directly by the command is refused under replay, so nothing runs live by
accident.
"""
import atexit
import contextlib
import os
import sys
from pathlib import Path

MODE = 'AGENT_TRACER_CASSETTE_MODE'
PATH = 'AGENT_TRACER_CASSETTE_PATH'
RUN_ID = 'AGENT_TRACER_CASSETTE_RUN_ID'
MISS = 'AGENT_TRACER_CASSETTE_MISS'
NETWORK = 'AGENT_TRACER_CASSETTE_NETWORK'
REPORT = 'AGENT_TRACER_CASSETTE_REPORT'
REDACT = 'AGENT_TRACER_CASSETTE_REDACT'
STORE_REQUESTS = 'AGENT_TRACER_CASSETTE_STORE_REQUESTS'
TRACE = 'AGENT_TRACER_CASSETTE_TRACE'
CLAIM = 'AGENT_TRACER_CASSETTE_CLAIM'
VARIABLES = (MODE, PATH, RUN_ID, MISS, NETWORK, REPORT, REDACT, STORE_REQUESTS, TRACE, CLAIM)
REFUSED_EXIT = 70

_stack = None

SITECUSTOMIZE = '''\
# Written by agent-tracer for one record/replay run; removed when the run ends.
import importlib, importlib.util, os, sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_BACKEND = {backend!r}


def _agent_tracer_bootstrap():
    spec = importlib.util.find_spec('backend')
    locations = list(spec.submodule_search_locations or []) if spec else []
    if locations and os.path.realpath(locations[0]) == os.path.realpath(_BACKEND):
        return importlib.import_module('backend.cassette._bootstrap')
    # Another package named `backend` is first on sys.path: load ours under a private name.
    name = '_agent_tracer_backend'
    if name not in sys.modules:
        pkg = importlib.util.spec_from_file_location(name, os.path.join(_BACKEND, '__init__.py'),
                                                     submodule_search_locations=[_BACKEND])
        module = importlib.util.module_from_spec(pkg)
        sys.modules[name] = module
        pkg.loader.exec_module(module)
    return importlib.import_module(name + '.cassette._bootstrap')


try:
    _agent_tracer_bootstrap().activate_from_env()
except SystemExit as _exit:  # raising here would abort start-up with a fatal error instead
    sys.stderr.flush()
    os._exit(_exit.code if isinstance(_exit.code, int) else 1)
except Exception as _exc:
    sys.stderr.write('agent-tracer: could not start the cassette: %s\\n' % (_exc,))
    if os.environ.get('AGENT_TRACER_CASSETTE_MODE') == 'replay':
        sys.stderr.write('agent-tracer: refusing to run a replay live\\n')
        sys.stderr.flush()
        os._exit({refused})

try:  # keep any sitecustomize the environment already had
    from importlib.machinery import PathFinder
    _other = PathFinder.find_spec('sitecustomize', [p for p in sys.path
                                                    if os.path.realpath(p or '.') != os.path.realpath(_HERE)])
    if _other is not None and _other.loader is not None:
        _module = importlib.util.module_from_spec(_other)
        _other.loader.exec_module(_module)
except Exception as _exc:
    sys.stderr.write('agent-tracer: another sitecustomize failed: %s\\n' % (_exc,))
'''


def write_sitecustomize(directory):
    backend = str(Path(__file__).resolve().parent.parent)
    path = Path(directory) / 'sitecustomize.py'
    path.write_text(SITECUSTOMIZE.format(backend=backend, refused=REFUSED_EXIT), encoding='utf-8')
    return path


def _claim(env):
    claim = env.get(CLAIM)
    if not claim:
        return True
    try:
        os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        return True
    except FileExistsError:
        return False


def _forget(env):
    """Hide the run from subprocesses the agent starts."""
    here = str(Path(env.get(CLAIM, '')).parent) if env.get(CLAIM) else None
    for key in VARIABLES:
        env.pop(key, None)
    if here and env.get('PYTHONPATH'):
        parts = [p for p in env['PYTHONPATH'].split(os.pathsep) if p and os.path.realpath(p) != os.path.realpath(here)]
        if parts:
            env['PYTHONPATH'] = os.pathsep.join(parts)
        else:
            env.pop('PYTHONPATH', None)


def _telemetry(env, metadata):
    token = env.get('AGENT_TRACER_INGEST_TOKEN')
    if env.get(TRACE) != '1' or not token:
        return None
    from ..external_client import TelemetryClient
    client = TelemetryClient(env.get('AGENT_TRACER_URL', 'http://127.0.0.1:8000'), token)
    try:
        client.connect(metadata)
    except OSError as exc:
        sys.stderr.write(f'agent-tracer: not tracing this run, the server did not answer ({exc})\n')
        return None
    return client


def activate_from_env(env=None):
    """Enter record() or replay() for the rest of this process; returns the active mode or None."""
    global _stack
    env = os.environ if env is None else env
    mode = env.get(MODE)
    if mode not in ('record', 'replay') or _stack is not None:
        return None
    if not _claim(env):
        if mode == 'replay':
            sys.stderr.write('agent-tracer: only the first Python process of a replayed command is replayed; '
                             'refusing to run this one live\n')
            raise SystemExit(REFUSED_EXIT)
        sys.stderr.write('agent-tracer: only the first Python process of the command is recorded\n')
        _forget(env)
        return None
    from .core import record, replay
    settings = {k: env.get(k) for k in VARIABLES}
    _forget(env)
    stack = contextlib.ExitStack()
    if mode == 'record':
        telemetry = _telemetry(settings, {'source': 'cassette', 'mode': 'record', 'run_id': settings[RUN_ID]})
        active = stack.enter_context(record(settings[RUN_ID], path=settings[PATH], telemetry=telemetry,
                                            redaction=settings[REDACT] or None,
                                            store_requests=settings[STORE_REQUESTS] != '0'))
    else:
        telemetry = _telemetry(settings, {'source': 'cassette', 'mode': 'replay', 'run_id': settings[RUN_ID]})
        active = stack.enter_context(replay(Path(settings[PATH]), miss=settings[MISS] or 'fail',
                                            network=settings[NETWORK] == '1', report_path=settings[REPORT],
                                            telemetry=telemetry))
    _stack = stack
    atexit.register(stack.close)
    return active

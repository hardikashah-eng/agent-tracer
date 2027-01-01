"""TelemetryClient.tool() must run the tool and return its outcome even when the tracer is down.

Before the fix, an unreachable tracer stopped the tool from running (tool.before raised
URLError), and a tracer that failed after the tool ran turned a successful call into an
exception after its side effects, or replaced the tool's own exception with an HTTPError.
"""
import http.server
import json
import logging
import socket
import threading

import pytest

from backend.external_client import TelemetryClient


def _unused_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class _Tracer:
    """Local tracer stand-in: answers the first `healthy` events, then returns HTTP 503."""

    def __init__(self, healthy):
        self.healthy, self.kinds = healthy, []
        tracer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - http.server API
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if self.path.endswith('/events'):
                    tracer.kinds.append(body['kind'])
                    ok = len(tracer.kinds) <= tracer.healthy
                else:
                    ok = True
                self.send_response(200 if ok else 503)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'id': 'session-1'} if ok else {'detail': 'down'}).encode())

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def tracer_factory():
    started = []

    def start(healthy):
        started.append(_Tracer(healthy))
        return started[-1]

    yield start
    for tracer in started:
        tracer.close()


def _offline_client():
    client = TelemetryClient(f'http://127.0.0.1:{_unused_port()}', 'test-token')
    client.session_id = 'session-1'  # connected earlier; the tracer went away since
    return client


def test_unreachable_tracer_still_runs_the_tool():
    calls = []
    result = _offline_client().tool('add', {'a': 2, 'b': 3}, lambda a, b: calls.append((a, b)) or a + b)
    assert result == 5
    assert calls == [(2, 3)]


def test_unreachable_tracer_keeps_the_tools_own_exception():
    def broken():
        raise KeyError('missing')

    with pytest.raises(KeyError, match='missing'):
        _offline_client().tool('broken', {}, broken)


def test_tracer_failing_after_the_tool_ran_returns_its_result(tracer_factory):
    tracer = tracer_factory(healthy=1)  # tool.before is recorded, tool.after gets 503
    client = TelemetryClient(tracer.url, 'test-token')
    client.connect()
    calls = []
    assert client.tool('charge', {'amount': 7}, lambda amount: calls.append(amount) or 'paid') == 'paid'
    assert calls == [7]  # ran once; the caller has no reason to retry it
    assert tracer.kinds == ['tool.before', 'tool.after']


def test_tracer_failing_on_error_event_keeps_the_tools_exception(tracer_factory):
    tracer = tracer_factory(healthy=1)
    client = TelemetryClient(tracer.url, 'test-token')
    client.connect()

    def broken():
        raise ValueError('bad input')

    with pytest.raises(ValueError, match='bad input'):
        client.tool('broken', {}, broken)
    assert tracer.kinds == ['tool.before', 'tool.error']


def test_healthy_tracer_records_before_and_after(tracer_factory):
    tracer = tracer_factory(healthy=10)
    client = TelemetryClient(tracer.url, 'test-token')
    client.connect()
    assert client.tool('echo', {'x': 1}, lambda x: x) == 1
    assert tracer.kinds == ['tool.before', 'tool.after']


def test_outage_is_logged_once_per_client(caplog):
    client = _offline_client()
    with caplog.at_level(logging.WARNING, logger='backend.external_client'):
        client.tool('one', {}, lambda: 1)
        client.tool('two', {}, lambda: 2)
    warnings = [r for r in caplog.records if r.name == 'backend.external_client']
    assert len(warnings) == 1
    assert 'tool.before' in warnings[0].getMessage()


def test_tool_before_connect_is_still_a_usage_error():
    calls = []
    client = TelemetryClient(f'http://127.0.0.1:{_unused_port()}', 'test-token')
    with pytest.raises(RuntimeError, match='connect'):
        client.tool('add', {}, lambda: calls.append(1))
    assert calls == []


def test_emit_still_raises_so_callers_can_handle_it():
    with pytest.raises(OSError):
        _offline_client().emit('agent.start', 'agent', {})

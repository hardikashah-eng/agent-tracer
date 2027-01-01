"""`python -m backend.instrument` against a server that is up but refuses the session.

Before the fix, urllib's HTTPError (an OSError) fell into the "cannot reach the server ...
start it with `agent-tracer serve`" branch, so a wrong token sent the user to start a server
that was already running.
"""
import http.server
import socket
import threading

import pytest

from backend.instrument.__main__ import main as run_main


def _serve(status):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length') or 0))
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"detail": "refused"}')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def server_answering():
    servers = []

    def start(status):
        servers.append(_serve(status))
        return f'http://127.0.0.1:{servers[-1].server_port}'

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _run(url, monkeypatch, token='not-the-servers-token'):
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', token)
    ran = []
    with pytest.raises(SystemExit) as exc:
        run_main(['--url', url, 'agent.py'], run_path=lambda *a, **k: ran.append(a))
    assert ran == [], 'the agent must not run untraced when the session was refused'
    return str(exc.value)


@pytest.mark.parametrize('status', [401, 403])
def test_wrong_token_is_reported_as_rejected_not_unreachable(server_answering, monkeypatch, status):
    url = server_answering(status)
    message = _run(url, monkeypatch)
    assert f'rejected the ingest token (HTTP {status})' in message
    assert url in message and 'AGENT_TRACER_INGEST_TOKEN' in message
    assert 'cannot reach' not in message
    assert 'agent-tracer serve' not in message


def test_token_is_not_echoed(server_answering, monkeypatch):
    message = _run(server_answering(401), monkeypatch, token='tok-value-that-must-stay-private')
    assert 'tok-value-that-must-stay-private' not in message


def test_other_http_error_names_the_status_and_the_url(server_answering, monkeypatch):
    url = server_answering(404)
    message = _run(url, monkeypatch)
    assert 'answered HTTP 404' in message and url in message
    assert 'cannot reach' not in message


def test_closed_port_is_still_unreachable(monkeypatch):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    message = _run(f'http://127.0.0.1:{port}', monkeypatch)
    assert 'cannot reach the server' in message

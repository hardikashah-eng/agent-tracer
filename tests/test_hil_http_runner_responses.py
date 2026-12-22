"""HttpRunner must turn malformed farm answers into HilError and quote job IDs in URL paths."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from backend.hil.config import HilError
from backend.hil.runners import HttpRunner


def serve(body: bytes, content_type: str = 'application/json'):
    """Start a local farm that answers every request with 200 and ``body``; record each raw request path."""
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            length = int(self.headers.get('Content-Length') or 0)
            if length:
                self.rfile.read(length)
            paths.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    runner = HttpRunner({'url': f'http://127.0.0.1:{server.server_address[1]}', 'timeout_seconds': 5}, env={})
    return server, runner, paths


@pytest.fixture
def farm():
    servers = []

    def start(body, content_type='application/json'):
        server, runner, paths = serve(body, content_type)
        servers.append(server)
        return runner, paths

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_non_json_200_is_a_hil_error(farm):
    runner, _ = farm(b'<html>Sign in to the proxy</html>', 'text/html')
    with pytest.raises(HilError) as exc:
        runner.status('job-1')
    assert exc.value.code == 5
    assert 'not JSON' in str(exc.value)


def test_json_that_is_not_an_object_is_a_hil_error(farm):
    runner, _ = farm(b'["queued"]')
    with pytest.raises(HilError) as exc:
        runner.status('job-1')
    assert exc.value.code == 5


def test_submit_without_job_id_is_a_hil_error(farm):
    runner, _ = farm(json.dumps({'queue_position': 3}).encode())
    with pytest.raises(HilError) as exc:
        runner.submit({'build': 'b1'})
    assert exc.value.code == 5
    assert 'job_id' in str(exc.value)


@pytest.mark.parametrize('job_id', ['', None, 42, ['x']])
def test_submit_with_unusable_job_id_is_a_hil_error(farm, job_id):
    runner, _ = farm(json.dumps({'job_id': job_id}).encode())
    with pytest.raises(HilError):
        runner.submit({'build': 'b1'})


def test_submit_returns_the_job_id(farm):
    runner, _ = farm(json.dumps({'job_id': 'job-7'}).encode())
    assert runner.submit({'build': 'b1'}) == 'job-7'


def test_job_ids_are_quoted_in_the_url_path(farm):
    runner, paths = farm(json.dumps({'status': 'running', 'cancelled': True}).encode())
    assert runner.status('../admin?x=1#y') == {'status': 'running', 'cancelled': True}
    assert runner.cancel('a/b c') is True
    assert paths == ['/jobs/..%2Fadmin%3Fx%3D1%23y', '/jobs/a%2Fb%20c/cancel']

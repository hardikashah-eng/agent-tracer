"""Smoke-test a running agent-tracer server, such as the Docker image in CI.

    python tools/docker_smoke.py --url http://127.0.0.1:8000 --token T
        waits for the server, checks the UI is served, records one external session with one
        event, reads it back, and prints the session id on stdout.

    python tools/docker_smoke.py --url http://127.0.0.1:8000 --expect-session ID
        after a restart: checks that session ID is still there, restored from the trace store.

Standard library only, so it runs on a bare CI runner. Exits non-zero with a one-line reason.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

EVENT_NAME = 'docker-smoke'


class SmokeError(Exception):
    pass


def _request(url, *, data=None, token=None, timeout=5.0):
    headers = {'Accept': 'application/json, text/html'}
    body = None
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    if token:
        headers['X-Tracer-Token'] = token
    req = urllib.request.Request(url, data=body, headers=headers, method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status, response.headers.get('Content-Type', ''), response.read()


def _json(url, **kwargs):
    try:
        status, _, raw = _request(url, **kwargs)
    except urllib.error.HTTPError as exc:
        raise SmokeError(f'{url} answered HTTP {exc.code}') from exc
    try:
        return status, json.loads(raw)
    except ValueError as exc:
        raise SmokeError(f'{url} did not answer JSON') from exc


def wait_until_up(base, *, timeout=60.0, interval=0.5, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + timeout
    last = 'no answer'
    while clock() < deadline:
        try:
            status, content_type, body = _request(base + '/', timeout=2.0)
            return status, content_type, body
        except urllib.error.HTTPError as exc:
            last = f'HTTP {exc.code}'
        except (OSError, urllib.error.URLError) as exc:
            last = type(exc).__name__
        sleep(interval)
    raise SmokeError(f'server at {base} not up after {timeout:.0f}s ({last})')


def check_ui(status, content_type, body, *, require_ui=True):
    if status != 200:
        raise SmokeError(f'GET / answered HTTP {status}')
    if not require_ui:
        return
    if 'text/html' not in content_type or b'id="root"' not in body:
        raise SmokeError('GET / did not serve the built UI (index.html with the root element)')


def record_session(base, token):
    _, created = _json(base + '/api/external/sessions', data={'metadata': {'source': 'docker-smoke'}}, token=token)
    sid = created.get('id') if isinstance(created, dict) else None
    if not sid:
        raise SmokeError('creating an external session returned no id')
    _json(f'{base}/api/external/sessions/{sid}/events',
          data={'kind': 'tool.after', 'name': EVENT_NAME, 'payload': {'success': True}}, token=token)
    _, session = _json(f'{base}/api/sessions/{sid}')
    names = [event.get('name') for event in session.get('events', [])]
    if EVENT_NAME not in names:
        raise SmokeError(f'session {sid} does not hold the {EVENT_NAME} event')
    return sid


def check_restored(base, sid):
    _, session = _json(f'{base}/api/sessions/{sid}')
    if session.get('id') != sid:
        raise SmokeError(f'session {sid} is missing after restart')
    if not session.get('restored'):
        raise SmokeError(f'session {sid} was not restored from the trace store')
    if EVENT_NAME not in [event.get('name') for event in session.get('events', [])]:
        raise SmokeError(f'session {sid} lost its events across the restart')


def main(argv=None, *, out=sys.stdout, err=sys.stderr):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--url', default='http://127.0.0.1:8000', help='server base URL')
    parser.add_argument('--token', help='ingest token (AGENT_TRACER_INGEST_TOKEN) to record a session')
    parser.add_argument('--expect-session', metavar='ID', help='check that this session survived a restart')
    parser.add_argument('--timeout', type=float, default=60.0, help='seconds to wait for the server')
    parser.add_argument('--no-ui', action='store_true', help='do not require the built UI at /')
    args = parser.parse_args(argv)
    if not args.token and not args.expect_session:
        parser.error('give --token to record a session, or --expect-session to check one')
    base = args.url.rstrip('/')
    try:
        check_ui(*wait_until_up(base, timeout=args.timeout), require_ui=not args.no_ui)
        if args.expect_session:
            check_restored(base, args.expect_session)
            print(f'ok: session {args.expect_session} restored', file=err)
        if args.token:
            sid = record_session(base, args.token)
            print(sid, file=out)
            print(f'ok: UI served, session {sid} recorded and read back', file=err)
    except SmokeError as exc:
        print(f'docker smoke: {exc}', file=err)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

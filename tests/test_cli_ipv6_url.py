"""The launcher's printed and opened URL must be a valid URL for IPv6 binds (brackets around the literal).

No FastAPI needed: backend.cli imports the web app only when it starts uvicorn.
"""
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from backend import cli


def launch(monkeypatch, capsys, argv):
    started = []
    monkeypatch.setattr(cli.threading, 'Thread', lambda target, args, kwargs, daemon: SimpleNamespace(
        start=lambda: started.append(args)))
    code = cli.main(argv, run=lambda *a, **k: None, opener=lambda url: None, free=lambda host, port: True,
                    env={'AGENT_TRACER_DB': ':memory:', 'AGENT_TRACER_UI_DIR': '/nonexistent'})
    return code, started, capsys.readouterr().err


@pytest.mark.parametrize('host, url', [
    ('::1', 'http://[::1]:8123/'),
    ('fe80::1%eth0', 'http://[fe80::1%25eth0]:8123/'),
    ('2001:db8::5', 'http://[2001:db8::5]:8123/'),
    ('127.0.0.1', 'http://localhost:8123/'),
    ('0.0.0.0', 'http://localhost:8123/'),
    ('::', 'http://localhost:8123/'),
    ('localhost', 'http://localhost:8123/'),
    ('127.0.0.2', 'http://127.0.0.2:8123/'),
    ('192.168.1.5', 'http://192.168.1.5:8123/'),
    ('example.com', 'http://example.com:8123/'),
])
def test_server_url(host, url):
    assert cli.server_url(host, 8123) == url


@pytest.mark.parametrize('host, expected', [('::1', '::1'), ('2001:db8::5', '2001:db8::5')])
def test_ipv6_url_parses_back_to_the_bound_host_and_port(host, expected):
    parts = urlsplit(cli.server_url(host, 8123))
    assert parts.hostname == expected and parts.port == 8123


def test_open_on_ipv6_loopback_opens_a_bracketed_url(monkeypatch, capsys):
    code, started, err = launch(monkeypatch, capsys, ['open', '--host', '::1', '--port', '8123'])
    assert code == 0
    assert started == [('http://[::1]:8123/', '::1', 8123)]
    assert 'on http://[::1]:8123/' in err
    assert 'API docs: http://[::1]:8123/docs' in err
    assert 'http://::1' not in err


def test_remote_ipv6_bind_prints_a_bracketed_url(monkeypatch, capsys):
    code, started, err = launch(monkeypatch, capsys, ['serve', '--host', '2001:db8::5', '--allow-remote', '--port', '9000'])
    assert code == 0 and started == []
    assert 'on http://[2001:db8::5]:9000/' in err


def test_ipv4_and_default_urls_are_unchanged(monkeypatch, capsys):
    _, started, err = launch(monkeypatch, capsys, ['open', '--port', '8123'])
    assert started == [('http://localhost:8123/', '127.0.0.1', 8123)]
    assert 'on http://localhost:8123/' in err

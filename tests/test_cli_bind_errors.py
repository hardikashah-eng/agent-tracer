"""A bind error that is not "port in use" is reported as itself, not as a busy port.

On main, `port_free` returned False for every OSError, so an unresolvable `--host`, an address this
machine does not have, or a permission error on a low port came out as "port N is in use" or
"no free port in 8000-8019". No FastAPI import, so this runs without the API extras.
"""
import errno
import socket

import pytest

from backend import cli


def serve(argv):
    calls = []
    code = cli.main(argv, run=lambda *a, **k: calls.append(k), opener=lambda url: None,
                    free=cli.port_free, env={'AGENT_TRACER_DB': ':memory:'})
    return code, calls


def failing_bind(monkeypatch, exc):
    def bind(self, address):
        raise exc
    monkeypatch.setattr(socket.socket, 'bind', bind)


def test_unresolvable_host_is_not_reported_as_no_free_port(monkeypatch):
    failing_bind(monkeypatch, socket.gaierror(socket.EAI_NONAME, 'Name or service not known'))
    with pytest.raises(SystemExit) as info:
        serve(['serve', '--host', 'tracer-box.invalid', '--allow-remote'])
    message = str(info.value)
    assert 'cannot resolve --host tracer-box.invalid' in message
    assert 'no free port' not in message


def test_address_not_on_this_machine_names_the_real_error(monkeypatch):
    failing_bind(monkeypatch, OSError(errno.EADDRNOTAVAIL, 'Cannot assign requested address'))
    with pytest.raises(SystemExit) as info:
        serve(['serve', '--host', '192.0.2.55', '--allow-remote'])
    message = str(info.value)
    assert 'cannot bind 192.0.2.55 port 8000: Cannot assign requested address' in message
    assert 'is 192.0.2.55 an address of this machine?' in message
    assert 'no free port' not in message


def test_permission_denied_on_a_low_port_is_not_reported_as_in_use(monkeypatch):
    failing_bind(monkeypatch, PermissionError(errno.EACCES, 'Permission denied'))
    with pytest.raises(SystemExit) as info:
        serve(['serve', '--port', '80'])
    message = str(info.value)
    assert 'cannot bind 127.0.0.1 port 80: Permission denied' in message
    assert 'administrator' in message and 'in use' not in message


def test_bad_host_stops_at_the_first_port_instead_of_trying_twenty(monkeypatch):
    tried = []

    def bind(self, address):
        tried.append(address[1])
        raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')
    monkeypatch.setattr(socket.socket, 'bind', bind)
    with pytest.raises(SystemExit):
        cli.choose_port('tracer-box.invalid', None)
    assert tried == [cli.DEFAULT_PORT]


def test_port_in_use_still_steps_to_the_next_port(monkeypatch):
    real_bind = socket.socket.bind

    def bind(self, address):
        if address[1] == cli.DEFAULT_PORT:
            raise OSError(errno.EADDRINUSE, 'Address already in use')
        return real_bind(self, ('127.0.0.1', 0))
    monkeypatch.setattr(socket.socket, 'bind', bind)
    assert cli.choose_port('127.0.0.1', None) == cli.DEFAULT_PORT + 1
    with pytest.raises(SystemExit, match='is in use'):
        cli.choose_port('127.0.0.1', cli.DEFAULT_PORT)


def test_a_really_bound_port_is_reported_as_taken():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        assert cli.port_free('127.0.0.1', sock.getsockname()[1]) is False


def test_a_free_loopback_port_is_free():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    assert cli.port_free('127.0.0.1', port) is True

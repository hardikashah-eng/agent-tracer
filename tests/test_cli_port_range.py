"""--port outside 1-65535 is a clear usage error, not a traceback or a URL ending in :0.

No FastAPI import, so this runs where the API extras are not installed.
"""
import pytest

from backend import cli


def run_cli(argv, free=lambda host, port: True):
    calls, opened = [], []
    code = cli.main(argv, run=lambda *a, **k: calls.append((a, k)), opener=opened.append, free=free,
                    env={'AGENT_TRACER_DB': ':memory:'})
    return code, calls, opened


@pytest.mark.parametrize('port', [65536, 70000, -1])
def test_out_of_range_port_is_a_clear_error_with_the_real_port_check(port):
    # The real port_free: on main, bind() raised OverflowError out of main().
    with pytest.raises(SystemExit, match='between 1 and 65535'):
        run_cli(['serve', '--port', str(port)], free=cli.port_free)


def test_port_zero_does_not_start_a_server_on_an_unknown_port():
    # On main, port 0 bound fine, the server took a random port and the URL printed was http://localhost:0/.
    calls = []
    with pytest.raises(SystemExit, match='between 1 and 65535'):
        cli.main(['open', '--port', '0'], run=lambda *a, **k: calls.append(k), opener=lambda url: None,
                 free=cli.port_free, env={'AGENT_TRACER_DB': ':memory:'})
    assert calls == []


@pytest.mark.parametrize('port', [1, 8123, 65535])
def test_ports_at_and_inside_the_bounds_are_used(port):
    code, calls, _ = run_cli(['serve', '--port', str(port)])
    assert code == 0 and calls[0][1]['port'] == port


def test_choose_port_checks_the_range_before_asking_if_it_is_free():
    asked = []
    with pytest.raises(SystemExit, match='got 0'):
        cli.choose_port('127.0.0.1', 0, lambda h, p: asked.append(p) or True)
    assert asked == []


def test_default_port_search_is_unchanged():
    assert cli.choose_port('127.0.0.1', None, lambda h, p: p != 8000) == 8001

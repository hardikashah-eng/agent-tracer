"""`python -m backend.instrument -m pkg.agent ARGS...` passes ARGS to the module, as `python -m` does."""
import sys

import pytest

import backend.instrument.__main__ as runner


class FakeTelemetry:
    def __init__(self):
        self.events, self.metadata = [], None

    def connect(self, metadata=None):
        self.metadata = metadata
        return 'sid'

    def emit(self, kind, name, payload=None, *, call_id=None, parent_call_id=None):
        self.events.append((kind, name, payload))


@pytest.fixture
def run(monkeypatch):
    """Run the CLI with a fake server and a fake run_module; return what the module saw."""
    monkeypatch.setattr(sys, 'argv', list(sys.argv))
    monkeypatch.setattr(runner, 'autoinstrument', lambda **kwargs: [])  # never patch real SDKs here
    seen = {}

    def run_module(name, run_name, alter_sys):
        seen.update(module=name, argv=list(sys.argv))

    def go(argv):
        telemetry = FakeTelemetry()
        code = runner.main(argv, client_factory=lambda: telemetry, run_module=run_module,
                           run_path=lambda *a, **k: pytest.fail('ran a script, not the module'))
        return code, seen, telemetry
    return go


@pytest.mark.parametrize('argv, module, module_argv', [
    (['-m', 'pkg.agent', 'input.txt'], 'pkg.agent', ['pkg.agent', 'input.txt']),
    (['-m', 'pkg.agent', '--verbose', '-n', '3'], 'pkg.agent', ['pkg.agent', '--verbose', '-n', '3']),
    (['-m', 'pkg.agent', '--url', 'theirs'], 'pkg.agent', ['pkg.agent', '--url', 'theirs']),
    (['-m', 'pkg.agent', '-m', 'x'], 'pkg.agent', ['pkg.agent', '-m', 'x']),
    (['--capture-content', '-m', 'pkg.agent', 'a', 'b'], 'pkg.agent', ['pkg.agent', 'a', 'b']),
    (['--url', 'http://127.0.0.1:9', '-mpkg.agent', '--verbose'], 'pkg.agent', ['pkg.agent', '--verbose']),
    (['-mpkg.agent', 'input.txt'], 'pkg.agent', ['pkg.agent', 'input.txt']),
    (['-m', 'pkg.agent'], 'pkg.agent', ['pkg.agent']),
])
def test_module_gets_its_own_arguments(run, argv, module, module_argv):
    code, seen, telemetry = run(argv)
    assert code == 0
    assert seen == {'module': module, 'argv': module_argv}
    assert telemetry.metadata == {'source': 'autoinstrument', 'entrypoint': module}
    assert [k for k, _, _ in telemetry.events] == ['agent.start', 'agent.completed']


def test_runner_options_before_module_still_apply(monkeypatch):
    args = runner.build_parser().parse_args(runner._split_attached_module(
        ['--url', 'http://example.invalid:1', '--capture-content', '-m', 'pkg.agent', '--url', 'mine']))
    assert args.url == 'http://example.invalid:1' and args.capture_content
    assert args.module == ['pkg.agent', '--url', 'mine']


def test_script_arguments_unchanged(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'argv', list(sys.argv))
    monkeypatch.setattr(runner, 'autoinstrument', lambda **kwargs: [])
    seen = {}
    script = tmp_path / 'agent.py'

    def run_path(path, run_name):
        seen.update(path=path, argv=list(sys.argv))

    assert runner.main([str(script), '-m', 'not-a-module', '--x'], client_factory=FakeTelemetry, run_path=run_path) == 0
    assert seen == {'path': str(script), 'argv': [str(script), '-m', 'not-a-module', '--x']}


@pytest.mark.parametrize('argv', [['-m'], ['-m', ''], []])
def test_missing_module_or_script_is_a_usage_error(run, argv):
    with pytest.raises(SystemExit, match='script path or -m'):
        run(argv)

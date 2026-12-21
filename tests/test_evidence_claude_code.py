"""Evidence Pack recorder for Claude Code hooks (TRC-25): hook fixtures, the log, the builder, replay and the CLI."""
import concurrent.futures
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from backend import cli
from backend.evidence import load_schema, pack_digest, validate_pack
from backend.evidence import recorder
from backend.evidence.__main__ import main as evidence_cli
from backend.evidence.builder import (
    CHECK_ID,
    build_from_log,
    build_pack,
    compile_patterns,
    exit_status_may_be_masked,
    git_info,
    match_test,
    replay_log,
    strip_userinfo,
    ran_tests_after_last_edit,
)
from backend.evidence.validator import is_date_time
from backend.evidence.recorder import HOOK_FIELDS, append_record, hook_settings, read_log, run_hook, session_log_path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / 'tests' / 'fixtures' / 'claude_code_hooks'
COMMIT = '3f2b9c4d5e6f708192a3b4c5d6e7f8091a2b3c4d'
AT = '2026-12-21T12:00:00Z'


def fixture(name):
    return json.loads((FIXTURES / f'{name}.json').read_text(encoding='utf-8'))


def feed(event, log_dir, **kwargs):
    raw = event if isinstance(event, bytes) else json.dumps(event).encode('utf-8')
    err = io.StringIO()
    code = run_hook(io.BytesIO(raw), log_dir=log_dir, stderr=err, **kwargs)
    return code, err.getvalue()


def log_records(log_dir, session='abc123'):
    path = session_log_path(session, log_dir)
    return read_log(path)[0] if path.exists() else []


@pytest.fixture(scope='module')
def schema():
    return load_schema()


@pytest.fixture(autouse=True)
def _no_content_env(monkeypatch):
    monkeypatch.delenv(recorder.CONTENT_ENV, raising=False)


# --- hook fixtures, one per event type ---------------------------------------------------------------------------

EXPECTED = {
    'session_start': ('SessionStart', {'source': 'startup', 'model': 'claude-opus-5', 'cwd': '/home/user/ros2_ws'}),
    'user_prompt_submit': ('UserPromptSubmit', {'prompt_chars': 59,
                                                'prompt_id': '550e8400-e29b-41d4-a716-446655440000'}),
    'pre_tool_use_bash': ('PreToolUse', {'tool': 'Bash', 'tool_use_id': 'toolu_01BASH',
                                         'command': 'colcon test --packages-select nav2_controller'}),
    'post_tool_use_bash': ('PostToolUse', {'tool': 'Bash', 'status': 'ok', 'exit_code': 0, 'duration_ms': 41873}),
    'post_tool_use_failure_bash': ('PostToolUseFailure', {'tool': 'Bash', 'status': 'error', 'exit_code': 1}),
    'pre_tool_use_write': ('PreToolUse', {'tool': 'Write', 'path': 'src/odom.py', 'before': {'exists': False}}),
    'post_tool_use_write': ('PostToolUse', {'tool': 'Write', 'path': 'src/odom.py', 'status': 'ok'}),
    'pre_tool_use_edit': ('PreToolUse', {'tool': 'Edit', 'path': 'src/odom.py'}),
    'post_tool_use_edit': ('PostToolUse', {'tool': 'Edit', 'status': 'ok'}),
    'pre_tool_use_agent': ('PreToolUse', {'tool': 'Agent', 'subagent_type': 'Explore'}),
    'permission_denied': ('PermissionDenied', {'tool': 'Bash', 'status': 'denied',
                                               'reason': '[Irreversible Local Destruction]'}),
    'stop': ('Stop', {'stop_hook_active': False}),
    'subagent_stop': ('SubagentStop', {'agent_id': 'def456', 'agent_type': 'Explore'}),
    'session_end': ('SessionEnd', {'reason': 'prompt_input_exit'}),
}


def test_every_fixture_has_an_expectation():
    assert {p.stem for p in FIXTURES.glob('*.json')} == set(EXPECTED)


@pytest.mark.parametrize('name', sorted(EXPECTED))
def test_hook_fixture_is_recorded(tmp_path, name):
    event, fields = EXPECTED[name]
    code, err = feed(fixture(name), tmp_path)
    assert (code, err) == (0, '')
    [rec] = log_records(tmp_path)
    assert rec['event'] == event and rec['session_id'] == 'abc123' and rec['v'] == recorder.LOG_VERSION
    assert is_date_time(rec['recorded_at'])
    for key, value in fields.items():
        assert rec[key] == value, key


def test_hook_mapping_table_covers_the_installed_events():
    assert set(hook_settings()['hooks']) == set(HOOK_FIELDS)


def test_prompts_and_payloads_are_hashes_by_default(tmp_path):
    event = fixture('user_prompt_submit')
    feed(event, tmp_path)
    feed(fixture('post_tool_use_failure_bash'), tmp_path)
    feed(fixture('pre_tool_use_agent'), tmp_path)
    text = session_log_path('abc123', tmp_path).read_text(encoding='utf-8')
    prompt, failure, agent = log_records(tmp_path)
    assert prompt['prompt_sha256'] == hashlib.sha256(event['prompt'].encode()).hexdigest()
    assert 'odometry' not in text and 'prompt_text' not in text
    assert 'FAILED tests' not in text and failure['error_sha256']
    assert 'subscriber' not in text and agent['subagent_prompt_sha256']


def test_write_and_edit_keep_hunk_hashes_not_content(tmp_path):
    feed(fixture('post_tool_use_edit'), tmp_path)
    [rec] = log_records(tmp_path)
    [hunk] = rec['hunks']
    assert hunk == {'old_sha256': hashlib.sha256(b'DRIFT = 0').hexdigest(), 'old_lines': 1,
                    'new_sha256': hashlib.sha256(b'DRIFT = 0.0').hexdigest(), 'new_lines': 1}
    assert 'DRIFT' not in session_log_path('abc123', tmp_path).read_text(encoding='utf-8')


def test_with_content_keeps_masked_text(tmp_path, monkeypatch):
    event = fixture('user_prompt_submit')
    event['prompt'] = 'deploy with sk-ant-' + 'a' * 30 + ' please'
    feed(event, tmp_path, with_content=True)
    monkeypatch.setenv(recorder.CONTENT_ENV, '1')
    feed(fixture('post_tool_use_edit'), tmp_path)
    prompt, edit = log_records(tmp_path)
    assert prompt['prompt_text'] == 'deploy with [REDACTED:anthropic_key] please' and prompt['prompt_redacted'] is True
    assert prompt['prompt_sha256'] == hashlib.sha256(event['prompt'].encode()).hexdigest()
    assert edit['hunks'][0]['old_text'] == 'DRIFT = 0' and edit['hunks'][0]['new_text'] == 'DRIFT = 0.0'


def test_secrets_in_commands_are_masked_and_the_environment_is_never_read(tmp_path, monkeypatch):
    monkeypatch.setenv('ROBOT_API_TOKEN', 'env-secret-value-123456')
    event = fixture('pre_tool_use_bash')
    event['tool_input']['command'] = 'ANTHROPIC_API_KEY=sk-ant-' + 'b' * 30 + ' pytest -q'
    feed(event, tmp_path, with_content=True)
    text = session_log_path('abc123', tmp_path).read_text(encoding='utf-8')
    assert 'sk-ant-' not in text and '[REDACTED:anthropic_key] pytest -q' in text
    assert 'env-secret-value' not in text and 'ROBOT_API_TOKEN' not in text


def test_permission_mode_and_subagent_ids_are_kept(tmp_path):
    event = fixture('pre_tool_use_bash')
    event.update(agent_id='def456', agent_type='Explore')
    feed(event, tmp_path)
    [rec] = log_records(tmp_path)
    assert rec['permission_mode'] == 'default' and rec['agent_id'] == 'def456' and rec['agent_type'] == 'Explore'


def test_failed_call_seen_by_post_tool_use_reads_the_exit_code(tmp_path):
    event = fixture('post_tool_use_bash')
    event['tool_response'] = 'Exit code 2\nboom'
    feed(event, tmp_path)
    [rec] = log_records(tmp_path)
    assert rec['status'] == 'error' and rec['exit_code'] == 2


def test_unknown_event_is_still_logged(tmp_path):
    feed({'session_id': 'abc123', 'hook_event_name': 'PostToolBatch', 'cwd': '/x'}, tmp_path)
    [rec] = log_records(tmp_path)
    assert rec['event'] == 'PostToolBatch'


def test_session_ids_become_safe_file_names(tmp_path):
    feed({'session_id': '../../etc/passwd', 'hook_event_name': 'Stop'}, tmp_path)
    [path] = list(tmp_path.iterdir())
    assert path.parent == tmp_path and path.name.endswith('.jsonl') and '/' not in path.name
    assert not path.name.startswith('.')


# --- malformed input and failures never block the session ---------------------------------------------------------

@pytest.mark.parametrize('raw', [b'{bad', b'[1, 2]', b'"text"', b'', b'\xff\xfe', b'{"hook_event_name": "Stop"}',
                                 b'{"session_id": "", "hook_event_name": "Stop"}', b'{"session_id": 5}'])
def test_malformed_input_exits_zero_and_writes_nothing(tmp_path, raw):
    code, err = feed(raw, tmp_path)
    assert code == 0 and 'not recorded' in err
    assert list(tmp_path.iterdir()) == []


def test_oversized_input_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, 'MAX_STDIN_BYTES', 64)
    code, err = feed(fixture('pre_tool_use_bash'), tmp_path)
    assert code == 0 and 'larger than 64 bytes' in err and list(tmp_path.iterdir()) == []


def test_internal_errors_exit_zero(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('disk on fire')
    monkeypatch.setattr(recorder, 'append_record', boom)
    code, err = feed(fixture('stop'), tmp_path)
    assert code == 0 and 'RuntimeError: disk on fire' in err


def test_unwritable_log_dir_exits_zero(tmp_path):
    blocker = tmp_path / 'file'
    blocker.write_text('not a directory')
    code, err = feed(fixture('stop'), blocker / 'logs')
    assert code == 0 and 'not recorded' in err


@pytest.mark.skipif(not hasattr(signal, 'SIGALRM'), reason='needs SIGALRM')
def test_hook_bounds_its_own_run_time(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, 'handle', lambda *a, **k: time.sleep(10))
    start = time.monotonic()
    err = io.StringIO()
    assert run_hook(io.BytesIO(b'{}'), log_dir=tmp_path, time_limit=1, stderr=err) == 0
    assert time.monotonic() - start < 5 and 'gave up after 1s' in err.getvalue()


def test_hook_cli_never_exits_non_zero(tmp_path, capsys):
    stdin = sys.stdin
    try:
        sys.stdin = io.TextIOWrapper(io.BytesIO(b'not json'))
        assert evidence_cli(['hook', '--bogus-option', '--log-dir', str(tmp_path)]) == 0
        sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(fixture('stop')).encode()))
        assert cli.main(['evidence', 'hook', '--log-dir', str(tmp_path)]) == 0
    finally:
        sys.stdin = stdin
    out = capsys.readouterr()
    assert out.out == '' and 'ignoring --bogus-option' in out.err
    assert len(log_records(tmp_path)) == 1


def test_hook_subprocess_exits_zero_on_garbage(tmp_path):
    env = dict(os.environ, AGENT_TRACER_EVIDENCE_DIR=str(tmp_path))
    for stdin in (b'garbage', json.dumps(fixture('session_start')).encode()):
        proc = subprocess.run([sys.executable, '-m', 'backend.evidence', 'hook', '--nope'], input=stdin, cwd=ROOT,
                              env=env, capture_output=True, timeout=60)
        assert proc.returncode == 0 and proc.stdout == b''
    assert [r['event'] for r in log_records(tmp_path)] == ['SessionStart']


# --- concurrent appends --------------------------------------------------------------------------------------------

def _append_many(path, worker, count):
    for i in range(count):
        # Lines far above PIPE_BUF, so atomicity cannot come from small writes.
        append_record(path, {'event': 'PostToolUse', 'worker': worker, 'i': i, 'pad': 'x' * 20000})
    return worker


def _check_concurrent_log(path, workers, count):
    records, skipped = read_log(path)
    assert skipped == 0 and len(records) == workers * count
    for w in range(workers):
        assert [r['i'] for r in records if r['worker'] == w] == list(range(count))


def test_concurrent_appends_from_processes_never_interleave(tmp_path):
    path = tmp_path / 's.jsonl'
    with concurrent.futures.ProcessPoolExecutor(max_workers=6) as pool:
        list(pool.map(_append_many, [path] * 6, range(6), [40] * 6))
    _check_concurrent_log(path, 6, 40)


def test_concurrent_appends_from_threads_never_interleave(tmp_path):
    path = tmp_path / 's.jsonl'
    threads = [threading.Thread(target=_append_many, args=(path, w, 40)) for w in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _check_concurrent_log(path, 6, 40)


def test_log_file_is_private(tmp_path):
    feed(fixture('stop'), tmp_path / 'logs')
    path = session_log_path('abc123', tmp_path / 'logs')
    if os.name == 'posix':
        assert path.stat().st_mode & 0o077 == 0


# --- a recorded session -----------------------------------------------------------------------------------------------

class Session:
    """Drive the hook the way Claude Code does, changing real files between PreToolUse and PostToolUse."""

    def __init__(self, workdir, log_dir, session_id='sess-1', with_content=False):
        self.workdir, self.log_dir, self.sid, self.content = Path(workdir), Path(log_dir), session_id, with_content
        self.n = 0

    def emit(self, name, **fields):
        event = {'session_id': self.sid, 'transcript_path': '/tmp/t.jsonl', 'cwd': str(self.workdir),
                 'permission_mode': 'default', 'hook_event_name': name, **fields}
        code, err = feed(event, self.log_dir, with_content=self.content)
        assert (code, err) == (0, ''), err

    def call_id(self):
        self.n += 1
        return f'toolu_{self.n:04d}'

    def start(self, source='startup'):
        self.emit('SessionStart', source=source, model='claude-opus-5')

    def prompt(self, text):
        self.emit('UserPromptSubmit', prompt=text)

    def write(self, rel, content):
        tid, path = self.call_id(), str(self.workdir / rel)
        tool_input = {'file_path': path, 'content': content}
        self.emit('PreToolUse', tool_name='Write', tool_input=tool_input, tool_use_id=tid)
        existed = (self.workdir / rel).exists()
        (self.workdir / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.workdir / rel).write_text(content, encoding='utf-8')
        self.emit('PostToolUse', tool_name='Write', tool_input=tool_input, tool_use_id=tid,
                  tool_response={'filePath': path, 'type': 'update' if existed else 'create'})
        return tid

    def edit(self, rel, old, new):
        tid, path = self.call_id(), str(self.workdir / rel)
        tool_input = {'file_path': path, 'old_string': old, 'new_string': new, 'replace_all': False}
        self.emit('PreToolUse', tool_name='Edit', tool_input=tool_input, tool_use_id=tid)
        target = self.workdir / rel
        text = target.read_text(encoding='utf-8')
        if old not in text:
            self.emit('PostToolUseFailure', tool_name='Edit', tool_input=tool_input, tool_use_id=tid,
                      error='String to replace not found in file.')
            return tid
        target.write_text(text.replace(old, new, 1), encoding='utf-8')
        self.emit('PostToolUse', tool_name='Edit', tool_input=tool_input, tool_use_id=tid,
                  tool_response={'filePath': path})
        return tid

    def bash(self, command, exit_code=0, effect=None, interrupted=False):
        tid = self.call_id()
        tool_input = {'command': command, 'description': 'run', 'timeout': 120000, 'run_in_background': False}
        self.emit('PreToolUse', tool_name='Bash', tool_input=tool_input, tool_use_id=tid)
        if effect:
            effect()
        if exit_code == 0:
            self.emit('PostToolUse', tool_name='Bash', tool_input=tool_input, tool_use_id=tid,
                      tool_response={'stdout': 'ok', 'stderr': '', 'interrupted': interrupted, 'isImage': False})
        else:
            self.emit('PostToolUseFailure', tool_name='Bash', tool_input=tool_input, tool_use_id=tid,
                      error=f'Exit code {exit_code}\nFAILED', is_interrupt=False)
        return tid

    def stop(self):
        self.emit('Stop', stop_hook_active=False, last_assistant_message='done')

    def end(self):
        self.emit('SessionEnd', reason='other')

    @property
    def log(self):
        return session_log_path(self.sid, self.log_dir)


def ros2_workspace(root):
    pkg = root / 'src' / 'nav2_odom'
    (pkg / 'test').mkdir(parents=True)
    (pkg / 'nav2_odom').mkdir()
    (pkg / 'nav2_odom' / 'drift.py').write_text('GAIN = 1\n\ndef correct(x):\n    return x * GAIN\n', encoding='utf-8')
    (pkg / 'test' / 'test_drift.py').write_text('from nav2_odom.drift import correct\n', encoding='utf-8')
    return root


def record_typical_session(tmp_path, with_content=False):
    work = ros2_workspace(tmp_path / 'ws')
    start = tmp_path / 'start'
    shutil.copytree(work, start)
    s = Session(work, tmp_path / 'logs', with_content=with_content)
    s.start()
    s.prompt('Fix the odometry drift and add a regression test')
    s.bash('rg GAIN src')
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'GAIN = 1', 'GAIN = 0.98')
    s.write('src/nav2_odom/test/test_regression.py', 'def test_gain():\n    assert True\n')
    s.bash('colcon test --packages-select nav2_odom', exit_code=1)
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'return x * GAIN', 'return round(x * GAIN, 6)')
    s.bash('cd src/nav2_odom && python3 -m pytest -q test')
    s.stop()
    s.end()
    return s, start


def build(log, **kw):
    kw.setdefault('repository', 'github.com/example/nav2_odom')
    kw.setdefault('head_commit', COMMIT)
    kw.setdefault('created_at', AT)
    return build_from_log(log, **kw)


def test_recorded_session_builds_a_valid_pack(tmp_path, schema):
    s, _ = record_typical_session(tmp_path)
    pack = build(s.log)
    assert validate_pack(pack, schema) == []
    assert pack['integrity']['content_sha256'] == pack_digest(pack)
    traj = pack['trajectory']
    assert traj['recorder']['mode'] == 'hooks' and traj['complete'] is True
    assert [p['role'] for p in traj['prompts']] == ['user'] and traj['prompts'][0]['redacted'] is True
    assert [c['tool'] for c in traj['tool_calls']] == ['Bash', 'Edit', 'Write', 'Bash', 'Edit', 'Bash']
    assert [c['status'] for c in traj['tool_calls']] == ['ok', 'ok', 'ok', 'error', 'ok', 'ok']
    assert pack['sessions'][0]['source'] == 'claude-code-hooks' and pack['agent']['model'] == 'claude-opus-5'
    assert pack['sessions'][0]['trace_sha256'] == hashlib.sha256(s.log.read_bytes()).hexdigest()


def test_every_edit_is_tied_to_its_tool_call(tmp_path):
    s, _ = record_typical_session(tmp_path)
    pack = build(s.log)
    calls = {c['seq']: c for c in pack['trajectory']['tool_calls']}
    edits = pack['trajectory']['edits']
    assert [(e['path'], e['operation'], e['tool']) for e in edits] == [
        ('src/nav2_odom/nav2_odom/drift.py', 'modify', 'Edit'),
        ('src/nav2_odom/test/test_regression.py', 'create', 'Write'),
        ('src/nav2_odom/nav2_odom/drift.py', 'modify', 'Edit')]
    for e in edits:
        assert calls[e['seq']]['call_id'] == e['call_id'] and calls[e['seq']]['tool'] == e['tool']
        assert e['x-hunks'] and 'new_text' not in e['x-hunks'][0]
    assert edits[1]['is_test'] is True and edits[0]['is_test'] is False
    final = (s.workdir / 'src/nav2_odom/nav2_odom/drift.py').read_bytes()
    assert edits[2]['x-after_sha256'] == hashlib.sha256(final).hexdigest()
    assert edits[2]['x-before_sha256'] == edits[0]['x-after_sha256']
    files = {f['path']: f for f in pack['change']['files']}
    assert files['src/nav2_odom/test/test_regression.py']['change_type'] == 'added'
    assert files['src/nav2_odom/nav2_odom/drift.py']['change_type'] == 'modified'


def test_test_runs_are_recorded_with_exit_status(tmp_path):
    s, _ = record_typical_session(tmp_path)
    runs = build(s.log)['verification']
    assert [(r['tool'], r['passed'], r['x-exit_code'], r['source']) for r in runs] == [
        ('colcon-test', False, 1, 'recorded'), ('pytest', True, 0, 'recorded')]
    assert runs[1]['command'] == 'cd src/nav2_odom && python3 -m pytest -q test'


def test_recorded_session_replays_the_same_edit_order(tmp_path):
    s, start = record_typical_session(tmp_path, with_content=True)
    pack = build(s.log)
    result = replay_log(s.log, pack=pack, root=start)
    assert result['pack_order_matches'] is True and result['chain_breaks'] == []
    assert [o['seq'] for o in result['order']] == [e['seq'] for e in pack['trajectory']['edits']]
    assert [c['result'] for c in result['content']] == ['ok', 'ok', 'ok']


def test_replay_detects_a_reordered_pack(tmp_path):
    s, _ = record_typical_session(tmp_path)
    pack = build(s.log)
    pack['trajectory']['edits'].reverse()
    assert replay_log(s.log, pack=pack)['pack_order_matches'] is False


def test_replay_without_content_skips_instead_of_guessing(tmp_path):
    s, start = record_typical_session(tmp_path)
    assert {c['result'] for c in replay_log(s.log, root=start)['content']} == {'skipped'}


def test_replay_reports_a_wrong_starting_tree(tmp_path):
    s, start = record_typical_session(tmp_path, with_content=True)
    (start / 'src/nav2_odom/nav2_odom/drift.py').write_text('GAIN = 1\n# other\n', encoding='utf-8')
    results = [c['result'] for c in replay_log(s.log, root=start)['content']]
    assert results[0] == 'mismatch'


def test_tests_after_last_edit_true(tmp_path):
    s, _ = record_typical_session(tmp_path)
    pack = build(s.log)
    assert ran_tests_after_last_edit(pack) is True and pack['trajectory']['x-tests_after_last_edit'] is True
    [check] = pack['checks']
    assert check['id'] == CHECK_ID and check['status'] == 'pass'
    last_edit = max(e['seq'] for e in pack['trajectory']['edits'])
    assert check['findings'][0]['evidence_seqs'][0] == last_edit


def test_tests_after_last_edit_false_when_an_edit_follows_the_tests(tmp_path, schema):
    work = ros2_workspace(tmp_path / 'ws')
    s = Session(work, tmp_path / 'logs')
    s.start()
    s.prompt('tweak')
    s.bash('python -m pytest -q')
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'GAIN = 1', 'GAIN = 2')
    s.stop()
    pack = build(s.log)
    assert validate_pack(pack, schema) == []
    assert ran_tests_after_last_edit(pack) is False
    [check] = pack['checks']
    assert check['status'] == 'fail' and check['findings'][0]['paths'] == ['src/nav2_odom/nav2_odom/drift.py']


def test_failing_or_masked_runs_after_the_last_edit(tmp_path):
    work = ros2_workspace(tmp_path / 'ws')
    s = Session(work, tmp_path / 'logs')
    s.start()
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'GAIN = 1', 'GAIN = 2')
    s.bash('go test ./...', exit_code=2)
    assert build(s.log)['checks'][0]['status'] == 'fail'
    s.bash('pytest -q | tail -5')
    pack = build(s.log)
    assert pack['verification'][-1]['x-exit_status_may_be_masked'] is True
    assert pack['checks'][0]['status'] == 'warn'


def test_no_edits_means_no_verdict(tmp_path, schema):
    s = Session(tmp_path, tmp_path / 'logs')
    s.start()
    s.prompt('explain the code')
    s.bash('ls')
    pack = build(s.log)
    assert validate_pack(pack, schema) == [] and ran_tests_after_last_edit(pack) is None
    assert pack['checks'][0]['status'] == 'not_run' and 'edits' not in {k for k, v in pack['change'].items()}


def test_bash_edits_between_recorded_edits_are_flagged(tmp_path):
    work = ros2_workspace(tmp_path / 'ws')
    s = Session(work, tmp_path / 'logs')
    s.start()
    target = work / 'src/nav2_odom/nav2_odom/drift.py'
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'GAIN = 1', 'GAIN = 2')
    s.bash("sed -i 's/2/3/' drift.py", effect=lambda: target.write_text(target.read_text().replace('GAIN = 2', 'GAIN = 3')))
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'GAIN = 3', 'GAIN = 4')
    pack = build(s.log)
    assert any('without a recorded edit' in line for line in pack['limitations'])
    assert replay_log(s.log)['chain_breaks'] == [{'seq': 2, 'path': 'src/nav2_odom/nav2_odom/drift.py', 'previous_seq': 0}]


def test_failed_and_denied_calls_make_no_edit(tmp_path, schema):
    work = ros2_workspace(tmp_path / 'ws')
    s = Session(work, tmp_path / 'logs')
    s.start()
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'NOT THERE', 'x')
    s.emit('PreToolUse', tool_name='Bash', tool_input={'command': 'rm -rf build'}, tool_use_id='toolu_deny')
    s.emit('PermissionDenied', tool_name='Bash', tool_input={'command': 'rm -rf build'}, tool_use_id='toolu_deny',
           reason='[Destructive]')
    pack = build(s.log)
    assert validate_pack(pack, schema) == []
    assert pack['trajectory']['edits'] == []
    assert [c['status'] for c in pack['trajectory']['tool_calls']] == ['error', 'denied']


def test_subagent_prompts_and_unpaired_calls(tmp_path, schema):
    s = Session(tmp_path, tmp_path / 'logs')
    s.start()
    s.emit('PreToolUse', tool_name='Agent', tool_input={'prompt': 'find /odom users', 'subagent_type': 'Explore'},
           tool_use_id='toolu_agent')
    s.emit('PostToolUse', tool_name='Bash', tool_input={'command': 'pytest'}, tool_use_id='toolu_orphan',
           tool_response={'stdout': '', 'stderr': '', 'interrupted': False}, agent_id='def456')
    s.emit('PostToolUse', tool_name='Agent', tool_input={'prompt': 'find /odom users'}, tool_use_id='toolu_agent',
           tool_response={'status': 'completed'})
    pack = build(s.log)
    assert validate_pack(pack, schema) == []
    traj = pack['trajectory']
    assert [(p['role'], p['seq']) for p in traj['prompts']] == [('subagent', 1)]
    assert [(c['tool'], c['seq'], c['status']) for c in traj['tool_calls']] == [('Agent', 0, 'ok'), ('Bash', 2, 'ok')]
    assert traj['tool_calls'][1]['x-agent_id'] == 'def456'


def test_include_content_copies_recorded_text_only_when_asked(tmp_path, schema):
    s, _ = record_typical_session(tmp_path, with_content=True)
    plain = json.dumps(build(s.log))
    assert 'odometry drift' not in plain and 'GAIN = 0.98' not in plain
    full = build(s.log, include_content=True)
    assert validate_pack(full, schema) == []
    assert full['trajectory']['prompts'][0]['text'] == 'Fix the odometry drift and add a regression test'
    assert full['trajectory']['prompts'][0]['redacted'] is False
    assert full['trajectory']['edits'][0]['x-hunks'][0]['new_text'] == 'GAIN = 0.98'


def test_incomplete_and_damaged_logs_are_declared(tmp_path, schema):
    s = Session(tmp_path, tmp_path / 'logs')
    s.start(source='resume')
    s.bash('pytest')
    with open(s.log, 'ab') as handle:
        handle.write(b'{"truncated\n')
    pack = build(s.log)
    assert validate_pack(pack, schema) == [] and pack['trajectory']['complete'] is False
    assert any('could not be read' in line for line in pack['limitations'])


def test_background_test_runs_are_not_counted(tmp_path):
    s = Session(tmp_path, tmp_path / 'logs')
    s.start()
    tool_input = {'command': 'pytest', 'run_in_background': True}
    s.emit('PreToolUse', tool_name='Bash', tool_input=tool_input, tool_use_id='toolu_bg')
    s.emit('PostToolUse', tool_name='Bash', tool_input=tool_input, tool_use_id='toolu_bg',
           tool_response={'backgroundTaskId': 'b1'})
    pack = build(s.log)
    assert pack['verification'] == [] and any('background' in line for line in pack['limitations'])


def test_build_is_reproducible(tmp_path):
    s, _ = record_typical_session(tmp_path)
    assert build(s.log) == build(s.log)


def test_empty_log_is_an_error(tmp_path):
    from backend.evidence import PackError
    empty = tmp_path / 'empty.jsonl'
    empty.write_text('')
    with pytest.raises(PackError):
        build(empty)
    with pytest.raises(PackError):
        build_pack([], repository='r', head_commit=COMMIT)


# --- test command patterns -----------------------------------------------------------------------------------------

@pytest.mark.parametrize('command, expected', [
    ('pytest -q', 'pytest'),
    ('python3 -m pytest tests/test_odom.py', 'pytest'),
    ('cd src/pkg && uv run pytest', 'pytest'),
    ('PYTHONPATH=. timeout 300 pytest -x', 'pytest'),
    ('colcon test --packages-select nav2_controller && colcon test-result --verbose', 'colcon-test'),
    ('source install/setup.bash; ros2 launch_test test/launch.py', 'launch-test'),
    ('npm test', 'npm-test'),
    ('pnpm run test -- --watch=false', 'npm-test'),
    ('go test ./...', 'go-test'),
    ('cargo test --workspace', 'cargo-test'),
    ('ctest --output-on-failure', 'ctest'),
    ('bazel test //...', 'bazel-test'),
    ('make -j8 test', 'make-test'),
    ('./gradlew test', 'gradle'),
    ('pip install pytest', None),
    ('git commit -m "run pytest later"', None),
    ('echo pytest', None),
    ('colcon build --symlink-install', None),
    ('cat test_odom.py', None),
])
def test_default_test_patterns(command, expected):
    found = match_test(command, compile_patterns())
    assert (found[0] if found else None) == expected


def test_custom_test_patterns():
    patterns = compile_patterns([r'\bbin/hil_suite\b'], defaults=False)
    assert match_test('./bin/hil_suite --bench 3', patterns) == ('custom-1', 'unit_test')
    assert match_test('pytest', patterns) is None


@pytest.mark.parametrize('command, masked', [
    ('pytest', False), ('pytest || true', True), ('pytest | tee log.txt', True), ('pytest; exit 0', True),
    ('pytest && echo ok', False), ('pytest || echo failed', False),
])
def test_masked_exit_status(command, masked):
    assert exit_status_may_be_masked(command) is masked


# --- git details -----------------------------------------------------------------------------------------------------

def test_strip_userinfo():
    assert strip_userinfo('https://user:ghp_secret@github.com/a/b.git') == 'https://github.com/a/b.git'
    assert strip_userinfo('git@github.com:a/b.git') == 'git@github.com:a/b.git'


@pytest.mark.skipif(shutil.which('git') is None, reason='git not installed')
def test_git_info_and_build_cli_from_the_session_directory(tmp_path, capsys):
    work = ros2_workspace(tmp_path / 'ws')
    git = ['git', '-C', str(work), '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false']
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(work)], check=True)
    subprocess.run([*git, 'remote', 'add', 'origin', 'https://bot:token123@github.com/example/nav2_odom.git'], check=True)
    subprocess.run([*git, 'add', '.'], check=True)
    subprocess.run([*git, 'commit', '-q', '-m', 'init'], check=True)
    info = git_info(work)
    assert info['repository'] == 'https://github.com/example/nav2_odom.git' and info['branch'] == 'main'
    s = Session(work, tmp_path / 'logs')
    s.start()
    s.edit('src/nav2_odom/nav2_odom/drift.py', 'GAIN = 1', 'GAIN = 2')
    s.bash('pytest')
    out = tmp_path / 'pack.json'
    assert evidence_cli(['build', str(s.log), '-o', str(out), '--created-at', AT]) == 0
    pack = json.loads(out.read_text())
    assert pack['change']['head_commit'] == info['head_commit'] and 'token123' not in out.read_text()
    assert 'TESTS-AFTER-LAST-EDIT: pass' in capsys.readouterr().err
    assert evidence_cli(['validate', str(out)]) == 0


# --- CLI -------------------------------------------------------------------------------------------------------------

def test_build_cli_needs_a_head_commit(tmp_path, capsys):
    s = Session(tmp_path / 'nowhere', tmp_path / 'logs')
    s.start()
    assert evidence_cli(['build', str(s.log)]) == 2
    assert 'head_commit' in capsys.readouterr().err
    assert evidence_cli(['build', str(tmp_path / 'missing.jsonl'), '--repository', 'r', '--head-commit', COMMIT]) == 2


def test_build_cli_to_stdout_and_replay_cli(tmp_path, capsys):
    s, start = record_typical_session(tmp_path, with_content=True)
    assert evidence_cli(['build', str(s.log), '--repository', 'r', '--head-commit', COMMIT, '--created-at', AT,
                         '--test-pattern', r'\brg\b']) == 0
    pack = json.loads(capsys.readouterr().out)
    assert [r['tool'] for r in pack['verification']] == ['custom-1', 'colcon-test', 'pytest']
    path = tmp_path / 'pack.json'
    path.write_text(json.dumps(pack))
    assert evidence_cli(['replay', str(s.log), '--pack', str(path), '--root', str(start)]) == 0
    out = capsys.readouterr().out
    assert 'pack edit order: matches the log' in out and out.count(': ok') == 3
    pack['trajectory']['edits'].pop()
    path.write_text(json.dumps(pack))
    assert evidence_cli(['replay', str(s.log), '--pack', str(path), '--format', 'json']) == 1
    assert json.loads(capsys.readouterr().out)['pack_order_matches'] is False


def test_install_hooks_prints_and_writes_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(['evidence', 'install-hooks', '--with-content', '--log-dir', '/tmp/ev']) == 0
    out = capsys.readouterr()
    settings = json.loads(out.out)
    assert list(tmp_path.iterdir()) == []
    hooks = settings['hooks']
    assert set(hooks) == {'SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'PostToolUseFailure',
                          'PermissionDenied', 'Stop', 'SubagentStop', 'SessionEnd'}
    assert hooks['PreToolUse'][0]['matcher'] == '*' and 'matcher' not in hooks['UserPromptSubmit'][0]
    handler = hooks['PostToolUse'][0]['hooks'][0]
    assert handler == {'type': 'command', 'command': "agent-tracer evidence hook --with-content --log-dir '/tmp/ev'",
                       'timeout': 10}
    assert 'writes nothing' in out.err


def test_evidence_help_lists_the_new_commands(capsys):
    with pytest.raises(SystemExit):
        evidence_cli(['--help'])
    text = capsys.readouterr().out
    for name in ('hook', 'build', 'replay', 'install-hooks'):
        assert name in text


# --- docs ------------------------------------------------------------------------------------------------------------

def test_docs_describe_the_recorder():
    doc = (ROOT / 'docs' / 'evidence-pack.md').read_text(encoding='utf-8')
    section = doc.split('## Recording Claude Code sessions', 1)[1].split('\n## ', 1)[0]
    for needle in ('install-hooks', 'evidence build', 'evidence replay', '--with-content', 'PostToolUseFailure'):
        assert needle in section
    design = (ROOT / 'docs' / 'design' / '2026-12-21-claude-code-recorder.md').read_text(encoding='utf-8')
    assert '```mermaid' in design and 'TRC-25' in design
    for event in HOOK_FIELDS:
        assert event in design

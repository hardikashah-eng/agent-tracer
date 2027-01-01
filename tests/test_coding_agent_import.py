"""Claude Code and Codex CLI logs import as agent-tracer sessions, without code changes."""
import json
import os
import shutil
from pathlib import Path

import pytest

from backend.advisor.model import build_trace
from backend.diagnosis import diagnose
from backend.importers import default_paths, detect, discover, import_paths
from backend.importers import claude_code, codex
from backend.importers.__main__ import main as cli_main
from backend.importers.common import Timeline, bounded, parse_ts, preview
from backend.storage import SQLiteStore
from backend.tracer import Tracer

FIXTURES = Path(__file__).parent / 'fixtures' / 'coding_agents'
CLAUDE = FIXTURES / 'claude_session.jsonl'
CODEX = FIXTURES / 'codex_rollout.jsonl'


def kinds(events):
    return [(e['kind'], e['name']) for e in events]


def by_call(events, cid):
    return [e for e in events if e['call_id'] == cid]


def test_claude_code_session_becomes_llm_and_tool_calls():
    s = claude_code.parse(CLAUDE)
    ev = s['events']
    assert [e['seq'] for e in ev] == list(range(1, len(ev) + 1))
    assert [e['ts'] for e in ev] == sorted(e['ts'] for e in ev)
    assert ev[0]['kind'] == 'agent.start' and ev[0]['payload']['goal']['text'] == 'Fix the flaky login test'
    assert ev[-1]['kind'] == 'agent.completed' and s['status'] == 'completed'
    llm = [e for e in ev if e['kind'] == 'llm.after']
    assert [e['call_id'] for e in llm] == ['msg_1', 'msg_2', 'msg_3']
    # One API message split over two lines is one call; usage is not double counted.
    usage = llm[0]['payload']['usage']
    assert usage == {'input_tokens': 1000, 'output_tokens': 42, 'total_tokens': 1042, 'cached_tokens': 900,
                     'cache_read_input_tokens': 900, 'cache_creation_input_tokens': 90, 'uncached_input_tokens': 10}
    start = by_call(ev, 'msg_1')[0]
    assert start['kind'] == 'llm.before' and start['ts'] == parse_ts('2026-12-01T10:00:00Z')
    assert llm[0]['payload']['text'] == 'Let me run the tests.' and llm[0]['payload']['tool_calls'] == ['Bash']
    bash = by_call(ev, 'toolu_1')
    assert [e['kind'] for e in bash] == ['tool.before', 'tool.error']
    assert bash[0]['parent_call_id'] == 'msg_1' and bash[0]['payload']['arguments'] == {'command': 'pytest tests/test_login.py'}
    assert bash[1]['error']['message'] == '1 failed' and bash[1]['payload']['success'] is False
    edit = by_call(ev, 'toolu_2')
    assert edit[1]['kind'] == 'tool.after' and edit[1]['payload']['result'] == 'File updated'
    assert s['metadata']['skipped_lines'] == '1'
    assert s['metadata']['cwd'] == '/work/app' and s['metadata']['git_branch'] == 'main'
    assert s['metadata']['model'] == 'claude-opus-4-5'


def test_claude_thinking_is_never_imported():
    assert 'secret chain of thought' not in json.dumps(claude_code.parse(CLAUDE))


def test_claude_unanswered_tool_marks_session_interrupted(tmp_path):
    lines = CLAUDE.read_text().splitlines()
    path = tmp_path / 's.jsonl'
    path.write_text('\n'.join(lines[:4]) + '\n')
    s = claude_code.parse(path)
    assert s['status'] == 'interrupted'
    assert ('tool.incomplete', 'Bash') in kinds(s['events']) and s['events'][-1]['kind'] == 'agent.interrupted'


def test_claude_sidechain_and_compaction(tmp_path):
    rows = [
        {'type': 'user', 'sessionId': 's', 'timestamp': '2026-12-01T10:00:00Z', 'message': {'content': 'Go'}},
        {'type': 'user', 'sessionId': 's', 'timestamp': '2026-12-01T10:00:01Z', 'isCompactSummary': True,
         'message': {'content': 'Summary of earlier work'}},
        {'type': 'assistant', 'sessionId': 's', 'timestamp': '2026-12-01T10:00:02Z', 'isSidechain': True,
         'message': {'id': 'm', 'model': 'claude-haiku', 'content': [{'type': 'text', 'text': 'sub'}]}},
    ]
    path = tmp_path / 'agent-x.jsonl'
    path.write_text('\n'.join(json.dumps(r) for r in rows))
    ev = claude_code.parse(path)['events']
    assert ('context.compacted', 'user') in kinds(ev)
    assert by_call(ev, 'm')[0]['payload']['sidechain'] is True
    assert ev[0]['payload']['goal']['text'] == 'Go'


def test_codex_rollout_becomes_llm_and_tool_calls():
    s = codex.parse(CODEX)
    ev = s['events']
    assert ev[0]['kind'] == 'agent.start' and ev[0]['payload']['goal']['text'] == 'Add a health endpoint'
    assert ev[0]['payload']['session_id'] == 'codex-sess-1'
    llm = [e for e in ev if e['kind'] == 'llm.after']
    assert len(llm) == 3, 'duplicate token_count events must not create calls'
    assert llm[0]['name'] == 'gpt-5.1-codex'
    assert llm[0]['payload']['usage'] == {'input_tokens': 1000, 'output_tokens': 50, 'total_tokens': 1050,
                                          'cached_tokens': 200, 'cache_read_input_tokens': 200, 'reasoning_tokens': 20}
    first = by_call(ev, 'codex-response-1')
    assert first[0]['ts'] == parse_ts('2026-12-02T08:00:01Z') and first[1]['ts'] == parse_ts('2026-12-02T08:00:05.100Z')
    shell = by_call(ev, 'call_a')
    assert [e['kind'] for e in shell] == ['tool.before', 'tool.error']
    assert shell[0]['parent_call_id'] == 'codex-response-1' and shell[0]['payload']['arguments'] == {'command': 'ls'}
    assert shell[1]['payload']['result'] == 'ls: cannot access'
    patch = by_call(ev, 'call_b')
    assert patch[0]['name'] == 'apply_patch' and patch[1]['kind'] == 'tool.after'
    assert by_call(ev, 'codex-response-2')[0]['ts'] == parse_ts('2026-12-02T08:00:07Z')
    assert llm[2]['payload']['text'] == 'Added /health.'
    assert s['status'] == 'completed' and s['metadata']['git_branch'] == 'feature/x'
    assert 'zzz' not in json.dumps(s) and 'AGENTS.md text' not in json.dumps(s)


def test_codex_response_without_token_count_ends_at_its_last_item(tmp_path):
    rows = [
        {'timestamp': '2026-12-02T08:00:00Z', 'type': 'session_meta', 'payload': {'id': 'x'}},
        {'timestamp': '2026-12-02T08:00:01Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'hi'}},
        {'timestamp': '2026-12-02T08:00:02Z', 'type': 'response_item',
         'payload': {'type': 'function_call', 'name': 'shell', 'arguments': 'not json', 'call_id': 'c'}},
        {'timestamp': '2026-12-02T08:00:30Z', 'type': 'response_item',
         'payload': {'type': 'function_call_output', 'call_id': 'c', 'output': 'Exit code: 1\nboom'}},
        {'timestamp': '2026-12-02T08:00:31Z', 'type': 'event_msg', 'payload': {'type': 'turn_aborted', 'reason': 'interrupted'}},
    ]
    path = tmp_path / 'rollout.jsonl'
    path.write_text('\n'.join(json.dumps(r) for r in rows))
    s = codex.parse(path)
    call = by_call(s['events'], 'codex-response-1')
    assert call[1]['ts'] == parse_ts('2026-12-02T08:00:02Z')
    assert by_call(s['events'], 'c')[0]['payload']['arguments'] == 'not json'
    assert by_call(s['events'], 'c')[1]['kind'] == 'tool.error'
    assert s['status'] == 'cancelled' and s['events'][-1]['kind'] == 'agent.cancelled'


def test_codex_open_tool_call_is_incomplete(tmp_path):
    rows = [{'timestamp': '2026-12-02T08:00:01Z', 'type': 'response_item',
             'payload': {'type': 'function_call', 'name': 'shell', 'arguments': '{}', 'call_id': 'c'}}]
    path = tmp_path / 'rollout.jsonl'
    path.write_text(json.dumps(rows[0]))
    s = codex.parse(path)
    assert s['status'] == 'interrupted' and ('tool.incomplete', 'shell') in kinds(s['events'])


def test_detect_and_discover(tmp_path):
    claude_dir = tmp_path / 'claude' / 'projects' / '-work-app'
    codex_dir = tmp_path / 'codex' / 'sessions' / '2026' / '12' / '02'
    claude_dir.mkdir(parents=True), codex_dir.mkdir(parents=True)
    shutil.copy(CLAUDE, claude_dir / 'sess.jsonl')
    shutil.copy(CODEX, codex_dir / 'rollout-1.jsonl')
    (claude_dir / 'other.jsonl').write_text('{"hello": "world"}\n')
    (claude_dir / 'notes.txt').write_text('x')
    assert detect(claude_dir / 'sess.jsonl') == 'claude-code'
    assert detect(codex_dir / 'rollout-1.jsonl') == 'codex'
    assert detect(claude_dir / 'other.jsonl') is None
    found = list(discover([tmp_path, claude_dir / 'sess.jsonl']))
    assert sorted(s for s, _ in found) == ['claude-code', 'codex'], 'each file once, unsupported files skipped'
    old = codex_dir / 'rollout-1.jsonl'
    os.utime(old, (0, 0))
    assert [s for s, _ in discover([tmp_path], since=1)] == ['claude-code']


def test_default_paths_respect_env(tmp_path):
    (tmp_path / 'c' / 'projects').mkdir(parents=True)
    (tmp_path / 'x' / 'sessions').mkdir(parents=True)
    env = {'CLAUDE_CONFIG_DIR': str(tmp_path / 'c'), 'CODEX_HOME': str(tmp_path / 'x'), 'GEMINI_CLI_HOME': str(tmp_path)}
    assert default_paths(env) == [tmp_path / 'c' / 'projects', tmp_path / 'x' / 'sessions']


def test_import_is_idempotent_and_persists(tmp_path):
    logs = tmp_path / 'logs'
    logs.mkdir()
    shutil.copy(CLAUDE, logs / 'a.jsonl')
    shutil.copy(CODEX, logs / 'b.jsonl')
    db = tmp_path / 'db.sqlite3'
    tracer = Tracer(SQLiteStore(db))
    first = import_paths([logs], tracer)
    assert first['imported'] == 2 and first['failed'] == 0
    again = import_paths([logs], tracer)
    assert again['imported'] == 0 and again['unchanged'] == 2
    with open(logs / 'b.jsonl', 'a') as f:
        f.write(json.dumps({'timestamp': '2026-12-02T08:01:00Z', 'type': 'event_msg',
                            'payload': {'type': 'user_message', 'message': 'one more'}}) + '\n')
    changed = import_paths([logs], tracer)
    assert changed['imported'] == 1 and len(tracer.all()) == 2
    restored = Tracer(SQLiteStore(db))
    sessions = {s.metadata['source']: s for s in restored.all()}
    assert set(sessions) == {'claude-code', 'codex'}
    assert sessions['claude-code'].status == 'completed' and sessions['claude-code'].restored
    assert sessions['codex'].recorded_at == parse_ts('2026-12-02T08:01:00Z')


def test_dry_run_and_limit(tmp_path):
    tracer = Tracer()
    stats = import_paths([FIXTURES], tracer, dry_run=True)
    assert stats['imported'] == 2 and tracer.all() == []
    assert import_paths([FIXTURES], tracer, limit=1)['imported'] == 1 and len(tracer.all()) == 1


def test_imported_sessions_feed_existing_analysis():
    tracer = Tracer()
    import_paths([FIXTURES], tracer)
    for s in tracer.all():
        trace = build_trace(s.id, s.events, status=s.status, metadata=s.metadata)
        assert trace.llm_calls and trace.tool_calls and trace.goal
        assert any(not call.ok for call in trace.tool_calls)
        assert all(call.cached_tokens for call in trace.llm_calls), 'advisor sees cached input tokens'
        assert diagnose(s.events, s.status)['hypotheses'], 'tool failures surface as root-cause hypotheses'


def test_cli_json_summary(tmp_path, capsys):
    tracer = Tracer()
    assert cli_main([str(FIXTURES), '--json'], tracer=tracer) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['imported'] == 2 and {s['source'] for s in out['sessions']} == {'claude-code', 'codex'}
    assert cli_main([str(FIXTURES)], tracer=tracer) == 0
    assert 'imported 0 sessions (2 unchanged' in capsys.readouterr().out


def test_cli_without_logs(monkeypatch, capsys):
    monkeypatch.setattr('backend.importers.__main__.default_paths', lambda: [])
    assert cli_main([], tracer=Tracer()) == 1


def test_helpers():
    assert parse_ts('2026-12-01T10:00:00Z') == parse_ts('2026-12-01T10:00:00+00:00')
    assert parse_ts('nope') is None and parse_ts(None) is None
    assert preview('x' * 10, 4) == 'xxxx... [6 more chars]'
    assert bounded({'a': 1}) == {'a': 1}
    assert isinstance(bounded({'a': 'x' * 5000}), str)
    t = Timeline()
    t.add(None, 'a', 'n')
    t.add(2.0, 'b', 'n')
    t.add(None, 'c', 'n')
    t.add(1.0, 'd', 'n')
    assert [(e['kind'], e['ts']) for e in t.events()] == [('a', 1.0), ('d', 1.0), ('b', 2.0), ('c', 2.0)]


@pytest.mark.parametrize('content', ['', '\n\n', '[1, 2]\n', '{"type": "summary"}\n'])
def test_empty_or_unsupported_files_import_nothing(tmp_path, content):
    path = tmp_path / 'x.jsonl'
    path.write_text(content)
    assert claude_code.parse(path) is None and codex.parse(path) is None


def test_newer_claude_record_types_are_detected_but_not_activity(tmp_path):
    path = tmp_path / 'links.jsonl'
    path.write_text(json.dumps({'type': 'pr-link', 'sessionId': 's', 'timestamp': '2026-12-01T10:00:00Z',
                                'prUrl': 'https://example.invalid/pr/1'}) + '\n')
    assert detect(path) == 'claude-code'
    stats = import_paths([path], Tracer())
    assert stats['empty'] == 1 and stats['imported'] == 0

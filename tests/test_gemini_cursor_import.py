"""Gemini CLI and Cursor logs import as agent-tracer sessions (TRC-14). All inputs are synthetic."""
import hashlib
import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from backend.advisor.model import build_trace
from backend.diagnosis import diagnose
from backend.importers import cursor, default_paths, detect, discover, gemini, import_paths
from backend.importers import common
from backend.importers.__main__ import main as cli_main
from backend.importers.common import parse_ts
from backend.storage import SQLiteStore
from backend.tracer import Tracer

FIXTURES = Path(__file__).parent / 'fixtures' / 'gemini_cursor'
GEMINI = FIXTURES / 'gemini_session.jsonl'
CHECKPOINT = FIXTURES / 'checkpoint-refactor.json'
GEMINI_STREAM = FIXTURES / 'gemini_stream.jsonl'
CURSOR = FIXTURES / 'cursor_stream.jsonl'
FAKE_KEY = 'sk-proj-FAKEfakeFAKEfake0123456789'


def kinds(events):
    return [(e['kind'], e['name']) for e in events]


def by_call(events, cid):
    return [e for e in events if e['call_id'] == cid]


def write_jsonl(path, rows):
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    return path


def well_formed(session):
    ev = session['events']
    assert [e['seq'] for e in ev] == list(range(1, len(ev) + 1))
    assert [e['ts'] for e in ev] == sorted(e['ts'] for e in ev)
    assert ev[0]['kind'] == 'agent.start' and ev[-1]['kind'].startswith('agent.')
    return ev


# ------------------------------------------------------------------ Gemini CLI session recordings

def test_gemini_session_becomes_llm_and_tool_calls():
    s = gemini.parse(GEMINI)
    ev = well_formed(s)
    assert s['status'] == 'completed' and ev[0]['payload']['goal']['text'] == 'Add input validation to signup'
    assert ev[0]['payload']['session_id'] == 'gemini-sess-1'
    llm = [e for e in ev if e['kind'] == 'llm.after']
    assert [e['call_id'] for e in llm] == ['g1', 'g2', 'g3'], 're-appended message records are one call'
    assert llm[0]['name'] == 'gemini-2.5-pro'
    assert llm[0]['payload']['usage'] == {
        'input_tokens': 1200, 'output_tokens': 80, 'total_tokens': 1280, 'cached_tokens': 800,
        'cache_read_input_tokens': 800, 'uncached_input_tokens': 400, 'reasoning_tokens': 50, 'tool_use_prompt_tokens': 0}
    assert by_call(ev, 'g1')[0]['ts'] == parse_ts('2026-12-03T10:00:01Z'), 'a call starts at the last input'
    assert llm[0]['ts'] == parse_ts('2026-12-03T10:00:04Z')
    shell = by_call(ev, 'tc1')
    assert [e['kind'] for e in shell] == ['tool.before', 'tool.error']
    assert shell[0]['parent_call_id'] == 'g1' and shell[0]['ts'] == parse_ts('2026-12-03T10:00:04Z')
    assert shell[1]['ts'] == parse_ts('2026-12-03T10:00:09Z'), 'the final record time is when the tool finished'
    assert shell[1]['error']['message'] == 'Command exited with code 1: 2 failed'
    assert by_call(ev, 'g2')[0]['ts'] == parse_ts('2026-12-03T10:00:09Z'), 'the next call starts after the tool'
    edit = by_call(ev, 'tc2')
    assert edit[1]['kind'] == 'tool.after' and edit[1]['payload']['status'] == 'success'
    assert edit[1]['payload']['result'].startswith('Successfully modified file'), '$patch replaces the tool result'
    assert edit[1]['payload']['file_edit'] == {'path': '/work/app/signup.py', 'new_file': False,
                                               'added_lines': 3, 'removed_lines': 1}
    assert ('agent.info', 'gemini-cli') in kinds(ev)
    assert s['metadata']['skipped_lines'] == '1' and s['metadata']['summary'] == 'Signup validation'
    assert s['metadata']['model'] == 'gemini-2.5-pro' and s['metadata']['project_hash'] == 'abc123'


def test_gemini_thoughts_are_never_imported():
    assert 'private thought text' not in json.dumps(gemini.parse(GEMINI))
    assert 'private thought text' not in json.dumps(gemini.parse_checkpoint(CHECKPOINT))


def _meta(**extra):
    return {'sessionId': 's1', 'projectHash': 'p', 'startTime': '2026-12-03T10:00:00Z', **extra}


def _msg(mid, kind, second, text='', **extra):
    return {'id': mid, 'timestamp': f'2026-12-03T10:00:{second:02d}Z', 'type': kind, 'content': text, **extra}


def test_gemini_rewind_remove_and_reorder(tmp_path):
    rows = [_meta(), _msg('u1', 'user', 1, 'first'), _msg('g1', 'gemini', 2, 'a'),
            _msg('u2', 'user', 3, 'abandoned'), _msg('g2', 'gemini', 4, 'b'),
            {'$rewindTo': 'u2'}, _msg('u3', 'user', 5, 'retry'), _msg('g3', 'gemini', 6, 'c'),
            _msg('w1', 'warning', 7, 'w'), {'$patch': {'removeIds': ['w1'], 'orderIds': ['g3', 'u3']}}]
    s = gemini.parse(write_jsonl(tmp_path / 'session-x.jsonl', rows))
    text = json.dumps(s)
    assert 'abandoned' not in text and 'agent.warning' not in text
    assert [e['call_id'] for e in s['events'] if e['kind'] == 'llm.after'] == ['g1', 'g3']
    assert s['metadata']['rewinds'] == '1'
    rows[5] = {'$rewindTo': 'missing'}  # an unknown id clears everything, as in Gemini CLI
    s = gemini.parse(write_jsonl(tmp_path / 'session-y.jsonl', rows[:7]))
    assert [e['payload'].get('text') for e in s['events'] if e['kind'] == 'user.message'] == ['retry']


def test_gemini_set_messages_and_legacy_document(tmp_path):
    rows = [_meta(), _msg('old', 'user', 1, 'gone'),
            {'$set': {'messages': [_msg('u1', 'user', 2, 'kept'), _msg('g1', 'gemini', 3, 'ok')]}}]
    s = gemini.parse(write_jsonl(tmp_path / 'session-a.jsonl', rows))
    assert s['events'][0]['payload']['goal']['text'] == 'kept'
    legacy = tmp_path / 'session-2026-01-01T00-00-legacy.json'
    legacy.write_text(json.dumps({**_meta(sessionId='legacy-1'), 'messages': rows[2]['$set']['messages']}))
    assert detect(legacy) == 'gemini-cli'
    s = gemini.parse(legacy)
    assert s['metadata']['native_session_id'] == 'legacy-1' and s['status'] == 'completed'


def test_gemini_unfinished_tools_error_messages_and_subagents(tmp_path):
    pending = _msg('g1', 'gemini', 2, '', toolCalls=[{'id': 't', 'name': 'run_shell_command', 'args': {},
                                                      'status': 'executing', 'timestamp': '2026-12-03T10:00:02Z'}])
    s = gemini.parse(write_jsonl(tmp_path / 'a.jsonl', [_meta(), _msg('u', 'user', 1, 'go'), pending]))
    assert s['status'] == 'interrupted' and ('tool.incomplete', 'run_shell_command') in kinds(s['events'])
    cancelled = dict(pending, toolCalls=[dict(pending['toolCalls'][0], status='cancelled')])
    s = gemini.parse(write_jsonl(tmp_path / 'b.jsonl', [_meta(), _msg('u', 'user', 1, 'go'), cancelled,
                                                        _msg('e', 'error', 3, 'API quota exceeded')]))
    assert s['status'] == 'failed' and s['events'][-1]['kind'] == 'agent.failed'
    assert by_call(s['events'], 't')[1]['payload']['status'] == 'cancelled'
    assert any(e['kind'] == 'agent.error' and e['error']['message'] == 'API quota exceeded' for e in s['events'])
    sub = _meta(sessionId='child', kind='subagent', subagentMetadata={'agentName': 'codebase_investigator',
                                                                      'parentSessionId': 'parent', 'parentCallId': 'tc9'})
    s = gemini.parse(write_jsonl(tmp_path / 'child.jsonl', [sub, _msg('u', 'user', 1, 'look'), _msg('g', 'gemini', 2, 'x')]))
    assert s['metadata']['kind'] == 'subagent' and s['metadata']['parent_session_id'] == 'parent'
    assert s['metadata']['parent_call_id'] == 'tc9' and by_call(s['events'], 'g')[0]['payload']['sidechain'] is True


@pytest.mark.parametrize('rows', [[], [_meta()], [_meta(), _msg('i', 'info', 1, 'hello')],
                                  [_msg('u', 'user', 1, 'no metadata line')]])
def test_gemini_sessions_without_activity_import_nothing(tmp_path, rows):
    assert gemini.parse(write_jsonl(tmp_path / 'x.jsonl', rows)) is None


# ------------------------------------------------------------------ Gemini CLI checkpoints and stream-json

def test_gemini_checkpoint_matches_calls_and_responses(tmp_path):
    s = gemini.parse_checkpoint(CHECKPOINT)
    ev = well_formed(s)
    assert s['status'] == 'completed' and s['metadata']['checkpoint_tag'] == 'refactor'
    assert 'no timestamps' in s['metadata']['timing']
    assert by_call(ev, 'fc1')[1]['payload']['result'] == 'config.py:3: def load_config'
    read = by_call(ev, 'gemini-checkpoint-response-2-tool-0')
    assert [e['kind'] for e in read] == ['tool.before', 'tool.error'], 'a response without id matches by name'
    bare = tmp_path / 'checkpoint-bare.json'
    bare.write_text(json.dumps(json.loads(CHECKPOINT.read_text())['history'][:2]))
    assert detect(bare) == 'gemini-checkpoint'
    assert gemini.parse_checkpoint(bare)['status'] == 'interrupted'


def test_gemini_stream_json():
    s = gemini.parse_stream(GEMINI_STREAM)
    ev = well_formed(s)
    assert s['status'] == 'completed' and s['metadata']['model'] == 'gemini-2.5-flash'
    first = by_call(ev, 'gemini-response-1')
    assert first[1]['payload']['text'] == 'Looking now.', 'delta messages are joined'
    assert first[1]['payload']['tool_calls'] == ['search_file_content']
    assert kinds(ev).index(('llm.after', 'gemini-2.5-flash')) < kinds(ev).index(('tool.before', 'search_file_content'))
    assert by_call(ev, 'read-1')[1]['error']['message'] == 'File not found: /nope'
    assert ('agent.warning', 'gemini-cli-stream') in kinds(ev)
    assert json.loads(s['metadata']['usage_total'])['total_tokens'] == 900


def test_gemini_stream_failed_and_cut_off(tmp_path):
    lines = GEMINI_STREAM.read_text().splitlines()
    cut = tmp_path / 'cut.jsonl'
    cut.write_text('\n'.join(lines[:7]))
    s = gemini.parse_stream(cut)
    assert s['status'] == 'interrupted' and ('tool.incomplete', 'read_file') in kinds(s['events'])
    failed = json.loads(lines[-1]) | {'status': 'error', 'error': {'type': 'API', 'message': 'quota'}}
    path = tmp_path / 'failed.jsonl'
    path.write_text('\n'.join(lines[:-1] + [json.dumps(failed)]))
    s = gemini.parse_stream(path)
    assert s['status'] == 'failed' and s['events'][-1]['payload']['error'] == 'quota'


# ------------------------------------------------------------------ Cursor CLI stream-json

def test_cursor_stream_json():
    s = cursor.parse(CURSOR)
    ev = well_formed(s)
    assert s['status'] == 'completed' and s['metadata']['cwd'] == '/work/web' and s['metadata']['model'] == 'gpt-5'
    assert 'approximate' in s['metadata']['timing']
    assert ev[-1]['ts'] - ev[0]['ts'] == pytest.approx(12.0), 'spread over duration_ms'
    names = [(e['name'], e['kind']) for e in ev if e['kind'].startswith('tool.')]
    assert names == [('read', 'tool.before'), ('read', 'tool.after'), ('shell', 'tool.before'), ('shell', 'tool.error'),
                     ('edit', 'tool.before'), ('edit', 'tool.after'), ('mcp_lint', 'tool.before'), ('mcp_lint', 'tool.error')]
    assert by_call(ev, 'c1')[0]['parent_call_id'] == 'cursor-response-1'
    assert by_call(ev, 'c2')[1]['payload']['result'] == '1 failing', 'non-zero exit code is a failure'
    assert by_call(ev, 'c3')[1]['payload']['file_edit'] == {'path': 'navbar.tsx', 'op': 'edit', 'added_lines': 2,
                                                            'removed_lines': 1}
    assert by_call(ev, 'c4')[0]['payload']['arguments'] == {'fix': True}
    assert by_call(ev, 'c4')[1]['error']['message'] == 'lint server unavailable'
    assert [e['payload'].get('text') for e in ev if e['kind'] == 'llm.after'][-1] == 'Fixed the selector.'


def test_cursor_stream_with_timestamps_error_and_cut_off(tmp_path):
    rows = [json.loads(line) for line in CURSOR.read_text().splitlines()]
    for i, row in enumerate(rows):
        row['timestamp_ms'] = 1_796_000_000_000 + i * 1000
    rows[-1].update(is_error=True, subtype='error', result='model refused')
    s = cursor.parse(write_jsonl(tmp_path / 'ts.jsonl', rows))
    assert 'timing' not in s['metadata'] and s['events'][0]['ts'] == 1_796_000_001.0
    assert s['status'] == 'failed' and s['events'][-1]['payload']['error'] == 'model refused'
    s = cursor.parse(write_jsonl(tmp_path / 'cut.jsonl', rows[:6]))
    assert s['status'] == 'interrupted' and ('tool.incomplete', 'shell') in kinds(s['events'])


def test_cursor_tool_helpers():
    assert cursor.tool_parts({'function': {'name': 'f', 'arguments': 'not json'}}) == ('f', 'not json', None)
    assert cursor.tool_parts({}) == ('tool', {}, None)
    assert cursor.tool_outcome({'rejected': {'reason': 'user'}}) == ('{"reason": "user"}', True)
    assert cursor.tool_outcome({'success': {'exitCode': 0, 'stdout': 'ok', 'stderr': 'warn'}}) == ('ok\nwarn', False)
    assert cursor.normalize_usage({'inputTokens': 10, 'outputTokens': 2, 'cacheReadTokens': 5})['input_tokens'] == 15
    assert cursor.normalize_usage({}) is None
    assert cursor._ms('2026-12-05T08:00:00Z') == parse_ts('2026-12-05T08:00:00Z')
    assert cursor._ms('1796100000000') == cursor._ms(1_796_100_000) == 1_796_100_000.0
    assert cursor._ms(True) is None and cursor._ms(-1) is None


# ------------------------------------------------------------------ Cursor IDE state.vscdb (synthetic database)

def make_vscdb(path, composers, extra_rows=()):
    con = sqlite3.connect(path)
    con.execute('CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)')
    con.execute('CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)')
    rows = list(extra_rows)
    for data, bubbles in composers:
        rows.append((f'composerData:{data["composerId"]}', json.dumps(data)))
        rows += [(f'bubbleId:{data["composerId"]}:{b["bubbleId"]}', json.dumps(b)) for b in bubbles]
    con.executemany('INSERT INTO cursorDiskKV VALUES (?, ?)', rows)
    con.commit()
    con.close()
    return path


T0 = 1_796_100_000_000  # epoch ms


def ide_composer(cid='comp-1', version=3, inline=False):
    bubbles = [
        {'bubbleId': 'b1', 'type': 1, 'text': 'Upgrade the router', 'createdAt': T0 + 500},
        {'bubbleId': 'b2', 'type': 2, 'text': 'Checking usages.', 'thinking': {'text': 'private thought text'},
         'modelInfo': {'modelName': 'claude-4-sonnet'}, 'tokenCount': {'inputTokens': 900, 'outputTokens': 40},
         'timingInfo': {'clientStartTime': T0 + 1000, 'clientEndTime': T0 + 3000}},
        {'bubbleId': 'b3', 'type': 2, 'text': '', 'modelInfo': {'modelName': 'claude-4-sonnet'},
         'timingInfo': {'clientStartTime': T0 + 3000, 'clientEndTime': T0 + 5000},
         'toolFormerData': {'name': 'run_terminal_cmd', 'toolCallId': 'tool-1', 'status': 'completed',
                            'rawArgs': json.dumps({'command': 'npm run build'}), 'result': json.dumps({'output': 'built'})}},
        {'bubbleId': 'b4', 'type': 2, 'text': '', 'timingInfo': {'clientStartTime': T0 + 5000, 'clientEndTime': T0 + 6000},
         'toolFormerData': {'name': 'edit_file', 'toolCallId': 'tool-2', 'status': 'error',
                            'rawArgs': json.dumps({'target_file': 'src/router.ts'}),
                            'result': json.dumps({'error': 'conflict'})}},
        {'bubbleId': 'b5', 'type': 2, 'text': 'Router upgraded.', 'tokenCount': {'inputTokens': 1200, 'outputTokens': 20},
         'timingInfo': {'clientStartTime': T0 + 7000, 'clientEndTime': T0 + 9000}},
    ]
    data = {'_v': version, 'composerId': cid, 'name': 'Router upgrade', 'createdAt': T0, 'lastUpdatedAt': T0 + 9000}
    if inline:
        data['conversation'] = bubbles
        return data, []
    data['fullConversationHeadersOnly'] = [{'bubbleId': b['bubbleId'], 'type': b['type']} for b in bubbles]
    return data, bubbles


def test_cursor_ide_store_is_read_only_and_mapped(tmp_path):
    db = make_vscdb(tmp_path / 'state.vscdb', [ide_composer(), ide_composer('comp-old', inline=True),
                                               ({'composerId': 'empty', '_v': 3, 'fullConversationHeadersOnly': []}, [])])
    digest, mtime = hashlib.sha256(db.read_bytes()).hexdigest(), db.stat().st_mtime_ns
    assert detect(db) == 'cursor-ide' and cursor.looks_like_db(db)
    out = list(cursor.parse_all(db))
    assert [k for k, _ in out] == ['session', 'session', 'empty']
    s = out[0][1]
    ev = well_formed(s)
    assert 'undocumented' in s['metadata']['format_note'] and s['metadata']['cursor_schema_version'] == '3'
    assert ev[0]['payload']['goal']['text'] == 'Upgrade the router' and s['metadata']['model'] == 'claude-4-sonnet'
    llm = [e for e in ev if e['kind'] == 'llm.after']
    assert llm[0]['payload']['usage']['input_tokens'] == 900 and llm[0]['payload']['tool_calls'] == ['run_terminal_cmd']
    build = by_call(ev, 'tool-1')
    assert build[0]['payload']['arguments'] == {'command': 'npm run build'} and build[1]['kind'] == 'tool.after'
    assert build[0]['ts'] == (T0 + 3000) / 1000 and build[1]['ts'] == (T0 + 5000) / 1000
    assert by_call(ev, 'tool-2')[1]['kind'] == 'tool.error'
    assert 'private thought text' not in json.dumps(s)
    assert out[1][1]['events'][0]['payload']['goal']['text'] == 'Upgrade the router', 'inline conversation (older store)'
    assert hashlib.sha256(db.read_bytes()).hexdigest() == digest and db.stat().st_mtime_ns == mtime


def test_cursor_ide_unknown_schema_is_skipped_unless_allowed(tmp_path):
    db = make_vscdb(tmp_path / 'state.vscdb', [ide_composer('new', version=99), ide_composer('ok')])
    assert [k for k, _ in cursor.parse_all(db, env={})] == ['unsupported', 'session']
    assert [k for k, _ in cursor.parse_all(db, env={cursor.ANY_SCHEMA_ENV: '1'})] == ['session', 'session']
    stats = import_paths([db], Tracer(), dry_run=True)
    assert stats['unsupported'] == 1 and stats['imported'] == 1


def test_other_sqlite_files_are_not_cursor_stores(tmp_path):
    other = tmp_path / 'state.vscdb'
    sqlite3.connect(other).execute('CREATE TABLE ItemTable (key TEXT, value BLOB)').connection.close()
    assert detect(other) is None
    (tmp_path / 'junk.vscdb').write_bytes(b'not sqlite')
    assert detect(tmp_path / 'junk.vscdb') is None


def test_cursor_default_db_paths():
    assert cursor.default_db_paths({'HOME': '/h'}, 'darwin') == [
        Path('/h/Library/Application Support/Cursor/User/globalStorage/state.vscdb')]
    assert cursor.default_db_paths({'HOME': '/h'}, 'linux') == [Path('/h/.config/Cursor/User/globalStorage/state.vscdb')]
    assert cursor.default_db_paths({'HOME': '/h', 'APPDATA': '/a'}, 'win32') == [
        Path('/a/Cursor/User/globalStorage/state.vscdb')]


# ------------------------------------------------------------------ discovery, import, redaction, determinism

def test_detect_and_discover_every_format(tmp_path):
    chats = tmp_path / '.gemini' / 'tmp' / 'proj' / 'chats'
    chats.mkdir(parents=True)
    shutil.copy(GEMINI, chats / 'session-2026-12-03T10-00-gemini.jsonl')
    shutil.copy(CHECKPOINT, chats.parent / 'checkpoint-refactor.json')
    (chats.parent / 'logs.json').write_text('[]')
    (chats.parent / 'checkpoint-not-history.json').write_text('{"a": 1}')
    other = tmp_path / 'runs'
    other.mkdir()
    shutil.copy(GEMINI_STREAM, other / 'g.jsonl')
    shutil.copy(CURSOR, other / 'c.jsonl')
    make_vscdb(other / 'state.vscdb', [ide_composer()])
    found = sorted(s for s, _ in discover([tmp_path]))
    assert found == ['cursor-cli', 'cursor-ide', 'gemini-checkpoint', 'gemini-cli', 'gemini-cli-stream']


def test_default_paths_include_gemini(tmp_path):
    (tmp_path / '.gemini' / 'tmp').mkdir(parents=True)
    env = {'CLAUDE_CONFIG_DIR': str(tmp_path / 'none'), 'CODEX_HOME': str(tmp_path / 'none'), 'GEMINI_CLI_HOME': str(tmp_path)}
    assert default_paths(env) == [tmp_path / '.gemini' / 'tmp']


def test_import_redacts_secrets_and_is_idempotent(tmp_path):
    tracer = Tracer(SQLiteStore(tmp_path / 'db.sqlite3'), redaction='secrets')
    first = import_paths([FIXTURES], tracer)
    assert first['imported'] == 4 and first['failed'] == 0 and first['redacted'] >= 1
    stored = json.dumps([s.events for s in tracer.all()])
    assert FAKE_KEY not in stored and '[REDACTED:openai_key]' in stored
    again = import_paths([FIXTURES], tracer)
    assert again['imported'] == 0 and again['unchanged'] == 4
    restored = Tracer(SQLiteStore(tmp_path / 'db.sqlite3'))
    assert {s.metadata['source'] for s in restored.all()} == {'gemini-cli', 'gemini-checkpoint', 'gemini-cli-stream',
                                                              'cursor-cli'}
    off = Tracer(redaction='off')
    import_paths([GEMINI], off)
    assert FAKE_KEY in json.dumps(off.all()[0].events)


def test_strict_redaction_keeps_fingerprint_and_idempotency(tmp_path):
    db = make_vscdb(tmp_path / 'state.vscdb', [ide_composer()])
    tracer = Tracer(redaction='strict')
    assert import_paths([db, GEMINI], tracer)['imported'] == 2
    assert import_paths([db, GEMINI], tracer)['unchanged'] == 2


def test_redaction_reaches_error_messages(tmp_path):
    rows = [_meta(), _msg('u', 'user', 1, 'go'),
            _msg('g', 'gemini', 2, '', toolCalls=[{'id': 't', 'name': 'x', 'args': {}, 'status': 'error',
                                                   'timestamp': '2026-12-03T10:00:03Z', 'result': [{'functionResponse': {
                                                       'name': 'x', 'response': {'error': f'bad key {FAKE_KEY}'}}}]}])]
    tracer = Tracer(redaction='secrets')
    import_paths([write_jsonl(tmp_path / 'session-r.jsonl', rows)], tracer)
    assert FAKE_KEY not in json.dumps(tracer.all()[0].events)


def test_parsing_is_deterministic(tmp_path):
    db = make_vscdb(tmp_path / 'state.vscdb', [ide_composer('b'), ide_composer('a')])
    for parse, path in ((gemini.parse, GEMINI), (gemini.parse_checkpoint, CHECKPOINT),
                        (gemini.parse_stream, GEMINI_STREAM), (cursor.parse, CURSOR)):
        assert json.dumps(parse(path), sort_keys=True) == json.dumps(parse(path), sort_keys=True)
    one, two = list(cursor.parse_all(db)), list(cursor.parse_all(db))
    assert one == two and [s['metadata']['native_session_id'] for _, s in one] == ['a', 'b']
    ids = [s['id'] for s in import_paths([FIXTURES], Tracer(), dry_run=True)['sessions']]
    assert ids == [s['id'] for s in import_paths([FIXTURES], Tracer(), dry_run=True)['sessions']]


def test_large_logs_are_streamed(tmp_path, monkeypatch):
    rows = [_meta()]
    for i in range(3000):
        rows.append({'id': f'u{i}', 'timestamp': f'2026-12-03T10:{i // 60 % 60:02d}:{i % 60:02d}Z', 'type': 'user',
                     'content': f'step {i}'})
        call = {'id': f'g{i}', 'timestamp': rows[-1]['timestamp'], 'type': 'gemini', 'content': 'ok',
                'toolCalls': [{'id': f't{i}', 'name': 'read_file', 'args': {}, 'status': 'scheduled'}]}
        rows += [call, dict(call, toolCalls=[dict(call['toolCalls'][0], status='success', result='x' * 3000)])]
    s = gemini.parse(write_jsonl(tmp_path / 'big.jsonl', rows))
    assert sum(e['kind'] == 'llm.after' for e in s['events']) == 3000
    assert all(len(e['payload'].get('result', '')) < 2100 for e in s['events']), 'results stay bounded previews'
    sid = 'big'
    cursor_rows = [{'type': 'system', 'subtype': 'init', 'session_id': sid, 'model': 'm'}]
    for i in range(10000):
        args = {'path': f'f{i}'}
        cursor_rows += [{'type': 'tool_call', 'subtype': 'started', 'call_id': f'c{i}', 'session_id': sid,
                         'tool_call': {'readToolCall': {'args': args}}},
                        {'type': 'tool_call', 'subtype': 'completed', 'call_id': f'c{i}', 'session_id': sid,
                         'tool_call': {'readToolCall': {'args': args, 'result': {'success': {'content': 'x'}}}}}]
    big = write_jsonl(tmp_path / 'cursor-big.jsonl', cursor_rows)
    assert sum(e['kind'] == 'tool.after' for e in cursor.parse(big)['events']) == 10000
    monkeypatch.setattr(common, 'MAX_LINES', 100)
    s = cursor.parse(big)
    assert int(s['metadata']['skipped_lines']) >= 1 and sum(e['kind'] == 'tool.after' for e in s['events']) < 100


def test_oversized_documents_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(gemini, 'MAX_DOCUMENT_BYTES', 10)
    path = tmp_path / 'checkpoint-big.json'
    shutil.copy(CHECKPOINT, path)
    with pytest.raises(ValueError):
        gemini.read_document(path, 10)
    stats = import_paths([path], Tracer(), dry_run=True)
    assert stats['imported'] == 0


@pytest.mark.parametrize('content', ['', '\n', '{not json\n', '[1, 2]\n', '{"type": "result"}\n'])
def test_malformed_inputs_import_nothing(tmp_path, content):
    path = tmp_path / 'x.jsonl'
    path.write_text(content)
    assert gemini.parse(path) is None and gemini.parse_stream(path) is None and cursor.parse(path) is None
    assert detect(path) is None


def test_imported_sessions_feed_existing_analysis(tmp_path):
    tracer = Tracer()
    import_paths([FIXTURES, make_vscdb(tmp_path / 'state.vscdb', [ide_composer()])], tracer)
    assert len(tracer.all()) == 5
    for s in tracer.all():
        trace = build_trace(s.id, s.events, status=s.status, metadata=s.metadata)
        assert trace.llm_calls and trace.tool_calls and trace.goal, s.metadata['source']
        assert any(not call.ok for call in trace.tool_calls), s.metadata['source']
        assert diagnose(s.events, s.status)['hypotheses'], s.metadata['source']


def test_cli_reads_cursor_ide_store_on_request(tmp_path, monkeypatch, capsys):
    db = make_vscdb(tmp_path / 'state.vscdb', [ide_composer(), ide_composer('x', version=99)])
    monkeypatch.setattr(cursor, 'default_db_paths', lambda: [db])
    assert cli_main([str(GEMINI), '--cursor-ide'], tracer=Tracer()) == 0
    out = capsys.readouterr().out
    assert 'imported 2 sessions' in out and 'skipped 1 Cursor chats' in out and 'cursor-ide' in out
    assert cli_main([str(FIXTURES), '--json', '--dry-run'], tracer=Tracer()) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary['imported'] == 4 and summary['unsupported'] == 0


def test_fixtures_are_labelled_synthetic():
    assert 'synthetic' in (FIXTURES / 'README.md').read_text().lower()
    for path in (GEMINI, CURSOR, GEMINI_STREAM):
        assert 'SYNTHETIC' in path.read_text().splitlines()[0]
    assert 'SYNTHETIC' in json.loads(CHECKPOINT.read_text())['_fixture']
    assert os.environ.get('AGENT_TRACER_DB') == ':memory:'

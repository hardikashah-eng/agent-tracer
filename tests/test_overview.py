import json
import os

os.environ['AGENT_TRACER_DB'] = ':memory:'

import pytest
from fastapi.testclient import TestClient

from backend import overview as ov
from backend.main import app
from backend.storage import SQLiteStore
from backend.tracer import Session, tracer


def ev(seq, ts, kind, name, payload=None, call_id=None):
    e = {'seq': seq, 'ts': ts, 'kind': kind, 'name': name, 'call_id': call_id, 'payload': payload or {}}
    if kind.endswith('.error'):
        e['error'] = {'type': 'timeout', 'message': (payload or {}).get('error')}
    return e


def failed_run(t0=1000.0):
    return {'id': 'fail-run-1', 'status': 'failed', 'metadata': {'branch': 'fix-login'}, 'events': [
        ev(1, t0, 'agent.start', 'agent', {'goal': {'id': 'g1', 'text': 'Fix the login tests'}}),
        ev(2, t0 + 1, 'llm.before', 'model-a', call_id='l1'),
        ev(3, t0 + 2, 'llm.after', 'model-a', {'usage': {'input_tokens': 100, 'output_tokens': 20}, 'cost_usd': 0.01}, call_id='l1'),
        ev(4, t0 + 3, 'tool.before', 'search', call_id='t1'),
        ev(5, t0 + 4, 'tool.error', 'search', {'error': 'upstream\n timeout'}, call_id='t1'),
        ev(6, t0 + 5, 'tool.before', 'search', call_id='t2'),
        ev(7, t0 + 6, 'tool.after', 'search', {'result': 'ok'}, call_id='t2'),
        ev(8, t0 + 7, 'tool.before', 'run_tests', call_id='t3'),
        ev(9, t0 + 75, 'agent.failed', 'agent', {'error': 'gave up'}),
    ]}


def running_run(t0=2000.0):
    return {'id': 'live-run-2', 'status': 'running', 'metadata': {}, 'events': [
        ev(1, t0, 'agent.start', 'agent', {'task': 'Refactor parser'}),
        ev(2, t0 + 0.25, 'llm.before', 'model-b', call_id='x'),
    ]}


def test_summary_of_a_failed_run():
    row = ov.summarize_session(failed_run())
    assert row == {**row, 'status': 'failed', 'goal': 'Fix the login tests', 'duration_s': 75.0, 'events': 9,
                   'llm_calls': 1, 'tool_calls': 3, 'models': ['model-a'], 'top_tools': {'search': 2, 'run_tests': 1},
                   'errors': 2, 'open_calls': 1, 'input_tokens': 100, 'output_tokens': 20, 'cost_usd': 0.01}
    assert row['first_error'] == {'seq': 5, 'kind': 'tool.error', 'name': 'search', 'message': 'upstream timeout'}
    assert row['headline'] == ('Failed after 1m 15s: 1 model and 3 tool calls; 2 errors, first in search: '
                               'upstream timeout; 1 call never finished.')


def test_summary_of_a_running_run_and_missing_usage():
    row = ov.summarize_session(running_run())
    assert row['goal'] == 'Refactor parser' and row['input_tokens'] is None and row['cost_usd'] is None
    assert row['headline'] == 'Running for 250ms: 1 model and 0 tool calls; 1 call never finished; last event llm.before model-b.'
    empty = ov.summarize_session({'id': 'e', 'status': 'completed', 'events': []})
    assert empty['duration_s'] is None and empty['headline'] == 'Completed after -: 0 model and 0 tool calls.'


@pytest.mark.parametrize('seconds,text', [(None, '-'), (0.05, '50ms'), (12.34, '12.3s'), (75, '1m 15s'), (3725, '1h 02m')])
def test_format_duration(seconds, text):
    assert ov.format_duration(seconds) == text


def test_filters_sort_and_counts():
    bodies = [failed_run(), running_run(), {'id': 'trial', 'status': 'completed', 'events': [],
                                            'metadata': {'analysis': 'paired-trials'}}]
    report = ov.overview(bodies)
    assert [r['id'] for r in report['sessions']] == ['live-run-2', 'fail-run-1']  # newest first, analysis hidden
    assert report['total'] == 2 and report['by_status'] == {'failed': 1, 'running': 1}
    assert [r['id'] for r in ov.overview(bodies, status='failed')['sessions']] == ['fail-run-1']
    assert [r['id'] for r in ov.overview(bodies, status=['failed', 'running'])['sessions']] == ['live-run-2', 'fail-run-1']
    assert [r['id'] for r in ov.overview(bodies, query='LOGIN')['sessions']] == ['fail-run-1']
    assert [r['id'] for r in ov.overview(bodies, query='timeout')['sessions']] == ['fail-run-1']
    assert [r['id'] for r in ov.overview(bodies, query='model-b')['sessions']] == ['live-run-2']
    assert [r['id'] for r in ov.overview(bodies, errors=False)['sessions']] == ['live-run-2']
    assert [r['id'] for r in ov.overview(bodies, since=1500)['sessions']] == ['live-run-2']
    limited = ov.overview(bodies, limit=1)
    assert len(limited['sessions']) == 1 and limited['matched'] == 2


def test_table_and_markdown():
    report = ov.overview([failed_run(), running_run()])
    table = ov.to_table(report, now=2060.0)
    lines = table.splitlines()
    assert lines[0].startswith('SESSION') and 'live-run-2 running' in lines[1] and '1m 00s' in lines[1]
    assert 'search: upstream timeout | Fix the login tests' in lines[2] and '120' in lines[2]
    assert lines[-1] == '2 of 2 sessions shown (failed 1, running 1).'
    md = ov.to_markdown(report)
    assert '| `fail-run-1` | failed | 1m 15s | 1 | 3 | 2 | Failed after' in md


def test_api_overview():
    s = tracer.create({'purpose': 'overview-api'})
    tracer.emit(s, 'agent.start', 'agent', {'goal': 'Overview API check'})
    tracer.emit(s, 'tool.before', 'search')
    tracer.emit(s, 'tool.error', 'search', {'error': 'boom'})
    tracer.emit(s, 'agent.failed', 'agent')
    with TestClient(app) as client:
        body = client.get('/api/overview', params={'q': 'overview api check'}).json()
        assert [r['id'] for r in body['sessions']] == [s.id]
        assert body['sessions'][0]['headline'].startswith('Failed after')
        assert client.get('/api/overview', params={'status': ['completed'], 'q': 'overview api'}).json()['sessions'] == []
        assert client.get('/api/overview', params={'errors': 'true', 'q': s.id}).json()['matched'] == 1
        assert client.get('/api/overview', params={'limit': 0}).status_code == 422


def test_cli(tmp_path, capsys):
    db = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(db)
    for body in (failed_run(), running_run()):
        store.save(Session(id=body['id'], status=body['status'], events=body['events'], seq=len(body['events']),
                           metadata=body['metadata']))
    store.close()
    assert ov.main(['--db', str(db), '--format', 'json', '--status', 'failed']) == 0
    assert [r['id'] for r in json.loads(capsys.readouterr().out)['sessions']] == ['fail-run-1']
    assert ov.main(['--db', str(db), '--errors']) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith('1 of 2 sessions shown')
    assert ov.main(['--db', str(db), '-q', 'parser', '--format', 'md']) == 0
    assert '`live-run-2`' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        ov.main(['--db', str(tmp_path / 'missing.sqlite3')])


def test_partial_token_coverage_is_not_a_complete_total():
    s = tracer.create({'purpose': 'partial-usage-example'})
    for cid, usage in [('a', {'input_tokens': 100}), ('b', {'output_tokens': 20})]:
        tracer.emit(s, 'llm.before', 'model', {'call_id': cid})
        tracer.emit(s, 'llm.after', 'model', {'call_id': cid, 'usage': usage})
    with TestClient(app) as client:
        report = client.get('/api/overview', params={'q': s.id}).json()
        row, = report['sessions']
        assert row['input_tokens'] == 100 and row['output_tokens'] == 20
        assert row['total_tokens'] is None
        assert row['token_coverage'] == {'input': {'reported': 1, 'calls': 2},
                                          'output': {'reported': 1, 'calls': 2}}
        assert 'in 100 (1/2); out 20 (1/2)' in ov.to_table(report)
    zero_run = {'events': [ev(1, 1.0, 'llm.before', 'model', call_id='z'),
                           ev(2, 2.0, 'llm.after', 'model', {'usage': {'input_tokens': 0}}, call_id='z')]}
    zero = ov.summarize_session(zero_run)
    assert zero['input_tokens'] == 0 and zero['output_tokens'] is None
    assert zero['token_coverage']['input'] == {'reported': 1, 'calls': 1}
    assert zero['total_tokens'] is None
    zero_run['events'].append(ev(3, 3.0, 'llm.before', 'model', call_id='open'))
    assert ov.summarize_session(zero_run)['token_coverage']['input']['calls'] == 2


def test_exact_token_total_only_with_complete_nonconflicting_fields():
    body = {'events': [ev(1, 1.0, 'llm.before', 'model', call_id='z'),
                       ev(2, 2.0, 'llm.after', 'model', {'usage': {'input_tokens': 0, 'output_tokens': 0}}, call_id='z')]}
    assert ov.summarize_session(body)['total_tokens'] == 0
    body['events'].append(dict(body['events'][-1], seq=3))
    assert ov.summarize_session(body)['token_coverage']['input'] == {'reported': 1, 'calls': 1}
    body['events'].append(ev(4, 4.0, 'llm.after', 'model', {'usage': {'input_tokens': 1}}, call_id='z'))
    row = ov.summarize_session(body)
    assert row['input_tokens'] is None and row['output_tokens'] == 0
    assert row['total_tokens'] is None

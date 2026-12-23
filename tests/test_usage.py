import json
import os

os.environ['AGENT_TRACER_DB'] = ':memory:'

import pytest
from fastapi.testclient import TestClient

from backend import usage
from backend.main import app
from backend.tracer import tracer

PRICES = {'models': [
    {'match': '^big-model', 'input': 3.0, 'output': 15.0, 'cached_input': 0.3,
     'tiers': [{'min_input_tokens': 200000, 'input': 6.0}]},
    {'match': 'model', 'input': 1.0, 'output': 2.0},
]}


def ev(seq, kind, name, payload=None, call_id=None, ts=None):
    return {'seq': seq, 'ts': ts if ts is not None else float(seq), 'kind': kind, 'name': name,
            'call_id': call_id, 'parent_call_id': None, 'payload': payload or {}}


def sample_events():
    return [
        ev(1, 'agent.start', 'agent'),
        ev(2, 'llm.before', 'big-model-1', call_id='a'),
        ev(3, 'llm.after', 'big-model-1', {'usage': {'input_tokens': 1000, 'output_tokens': 200,
                                                       'cache_read_input_tokens': 400}}, call_id='a'),
        ev(4, 'tool.before', 'search', {'arguments': {'q': 'x'}}, call_id='t1'),
        ev(6, 'tool.after', 'search', {'result': 'ok', 'cost_usd': 0.01}, call_id='t1'),
        ev(7, 'tool.before', 'search', call_id='t2'),
        ev(8, 'tool.error', 'search', {'error': 'timeout'}, call_id='t2'),
        ev(9, 'llm.before', 'proxy', call_id='b'),
        ev(10, 'llm.after', 'proxy', {'model': 'small-model', 'usage': {'prompt_tokens': 500, 'completion_tokens': 50,
                                                                     'completion_tokens_details': {'reasoning_tokens': 20}}},
           call_id='b'),
        ev(11, 'llm.before', 'mystery', call_id='c'),
        ev(12, 'llm.after', 'mystery', {'usage': {'input': 10, 'output': 5}}, call_id='c'),
        ev(13, 'llm.before', 'big-model-1', call_id='d'),
        ev(14, 'llm.after', 'big-model-1', {'usage': {'input_tokens': 5, 'output_tokens': 5}, 'cost_usd': 0.5}, call_id='d'),
        ev(15, 'llm.before', 'big-model-1', call_id='e'),
    ]


def test_call_usage_aliases_and_missing_values():
    assert usage.call_usage({'tokens': 42}) == {'input': None, 'output': None, 'cached': None, 'cache_write': None, 'reasoning': None, 'total': 42}
    u = usage.call_usage({'usage': {'prompt_tokens': 10, 'completion_tokens': 4,
                                    'prompt_tokens_details': {'cached_tokens': 3}}})
    assert u == {'input': 10, 'output': 4, 'cached': 3, 'cache_write': None, 'reasoning': None, 'total': 14}
    assert usage.call_usage({})['total'] is None
    assert usage.call_usage({'usage': {'input_tokens': -1, 'output_tokens': True}})['input'] is None


def test_infer_cost_cached_subset_and_tiers():
    prices = usage.load_prices(PRICES)
    big = usage.match_price('BIG-MODEL-1', prices)
    assert big['match'] == '^big-model'
    # 600 uncached input at $3/M, 400 cached at $0.30/M, 200 output at $15/M.
    assert usage.infer_cost({'input': 1000, 'output': 200, 'cached': 400}, big) == pytest.approx(0.00492)
    # At 200k input the tier doubles the input price but keeps output and cached prices.
    assert usage.infer_cost({'input': 200000, 'output': 0, 'cached': 0}, big) == pytest.approx(1.2)
    assert usage.infer_cost({'input': None, 'output': None, 'cached': None}, big) is None
    assert usage.match_price('other', prices) is None


@pytest.mark.parametrize('bad', [
    {'models': [{'input': 1, 'output': 1}]},
    {'models': [{'match': '(', 'input': 1, 'output': 1}]},
    {'models': [{'match': 'x', 'input': -1, 'output': 1}]},
    {'models': [{'match': 'x', 'input': 1, 'output': 1, 'tiers': [{'input': 2}]}]},
    {'models': [{'match': 'x', 'input': 1, 'output': 1, 'cached_input': 'free'}]},
    'not a table',
])
def test_load_prices_rejects_bad_tables(bad):
    with pytest.raises(ValueError):
        usage.load_prices(bad if isinstance(bad, dict) else {'models': bad})


def test_session_usage_by_model_and_tool():
    report = usage.session_usage(sample_events(), usage.load_prices(PRICES), 's1')
    big = report['by_model']['big-model-1']
    assert big['calls'] == 3 and big['input_tokens'] == 1005 and big['cached_input_tokens'] == 400
    assert big['reported_cost_usd'] == 0.5 and big['inferred_cost_usd'] == pytest.approx(0.00492)
    small = report['by_model']['small-model']  # the response's model name beats the event name
    assert small['reasoning_tokens'] == 20 and small['inferred_cost_usd'] == pytest.approx(0.0006)
    assert report['by_model']['mystery']['unpriced_calls'] == 1
    assert report['unpriced_models'] == ['mystery']
    search = report['by_tool']['search']
    assert search == {**search, 'calls': 2, 'errors': 1, 'reported_cost_usd': 0.01, 'duration_ms': 3000.0}
    open_calls = [c for c in report['calls'] if c['open']]
    assert [c['call_id'] for c in open_calls] == ['e']
    totals = report['totals']
    assert totals['cost_usd'] == pytest.approx(0.5 + 0.01 + 0.00492 + 0.0006)
    assert totals['calls'] == 7
    assert list(report['by_model'])[0] == 'big-model-1'  # ranked by cost


def test_without_prices_only_reported_costs_count():
    report = usage.session_usage(sample_events(), [], 's1')
    assert report['totals']['inferred_cost_usd'] == 0
    assert report['totals']['reported_cost_usd'] == pytest.approx(0.51)
    assert set(report['unpriced_models']) == {'big-model-1', 'small-model', 'mystery'}
    assert any('AGENT_TRACER_PRICES' in n for n in report['notes'])


def test_pairs_by_name_when_call_ids_are_missing():
    events = [ev(1, 'llm.before', 'm'), ev(2, 'llm.after', 'm', {'usage': {'input': 3, 'output': 1}}),
              ev(3, 'llm.after', 'm', {'usage': {'input': 1, 'output': 1}})]
    report = usage.session_usage(events)
    assert report['by_model']['m']['calls'] == 2
    assert [c['start_seq'] for c in report['calls']] == [1, None]


def test_sessions_rollup_and_markdown():
    report = usage.sessions_usage([{'id': 'a', 'events': sample_events()}, {'id': 'b', 'events': sample_events()}],
                                  usage.load_prices(PRICES))
    assert [s['session_id'] for s in report['sessions']] == ['a', 'b']
    assert report['by_tool']['search']['calls'] == 4
    md = usage.to_markdown(report)
    assert '## By model' in md and '| big-model-1 | 6 |' in md and '## By session' in md
    assert '| mystery | 2 |' in md and '2 unpriced' in md


def test_cli_reads_files_and_prices(tmp_path, capsys):
    sessions = tmp_path / 'sessions.json'
    sessions.write_text(json.dumps([{'id': 'x', 'events': sample_events()}]))
    prices = tmp_path / 'prices.json'
    prices.write_text(json.dumps(PRICES))
    assert usage.main([str(sessions), '--prices', str(prices), '--format', 'json']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['by_model']['small-model']['inferred_cost_usd'] == pytest.approx(0.0006)
    assert usage.main([str(sessions), '--session', 'nope', '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out)['totals']['calls'] == 0


def test_example_price_table_is_valid():
    assert len(usage.load_prices('examples/prices.example.json')) == 3


def test_usage_api(monkeypatch, tmp_path):
    prices = tmp_path / 'prices.json'
    prices.write_text(json.dumps(PRICES))
    monkeypatch.setenv('AGENT_TRACER_PRICES', str(prices))
    s = tracer.create({'purpose': 'usage-test'})
    tracer.emit(s, 'llm.before', 'small-model', {'call_id': 'k'})
    tracer.emit(s, 'llm.after', 'small-model', {'call_id': 'k', 'usage': {'input_tokens': 1000, 'output_tokens': 1000}})
    with TestClient(app) as client:
        body = client.get(f'/api/sessions/{s.id}/usage').json()
        assert body['session_id'] == s.id
        assert body['by_model']['small-model']['inferred_cost_usd'] == pytest.approx(0.003)
        many = client.get('/api/usage', params={'session_id': [s.id]}).json()
        assert many['totals']['inferred_cost_usd'] == pytest.approx(0.003)
        assert client.get('/api/sessions/missing/usage').status_code == 404
        prices.write_text('{"models": [{"match": "("}]}')
        assert client.get(f'/api/sessions/{s.id}/usage').status_code == 500

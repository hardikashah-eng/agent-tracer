"""Usage report keeps priced buckets whose cost is under $0.0000005 (no FastAPI needed)."""
import pytest

from backend import usage

PRICES = usage.load_prices({'models': [{'match': 'nano', 'input': 0.1, 'output': 0.4}]})


def _call(seq, call_id, model, payload, name='chat'):
    return [
        {'kind': 'llm.before', 'name': name, 'call_id': call_id, 'seq': seq, 'ts': seq, 'payload': {'model': model}},
        {'kind': 'llm.after', 'name': name, 'call_id': call_id, 'seq': seq + 1, 'ts': seq + 1, 'payload': payload},
    ]


def _tiny_session():
    # 3 input tokens at $0.10 per million: $0.0000003, which 6-decimal rounding made 0.
    return _call(1, 'a', 'gpt-nano', {'usage': {'input_tokens': 3, 'output_tokens': 0}})


def test_inferred_tiny_cost_survives_bucket_rounding():
    report = usage.session_usage(_tiny_session(), PRICES)
    assert report['calls'][0]['cost_usd'] == pytest.approx(3e-7)
    bucket = report['by_model']['gpt-nano']
    assert bucket['inferred_cost_usd'] == pytest.approx(3e-7)
    assert bucket['cost_usd'] == pytest.approx(3e-7)
    assert report['totals']['cost_usd'] == pytest.approx(3e-7)


def test_reported_tiny_cost_survives_bucket_rounding():
    events = _call(1, 'a', 'cheap-embed', {'usage': {'input_tokens': 4}, 'cost_usd': 2e-7})
    report = usage.session_usage(events, [])
    assert report['by_model']['cheap-embed']['reported_cost_usd'] == pytest.approx(2e-7)
    assert report['totals']['cost_usd'] == pytest.approx(2e-7)


def test_markdown_keeps_cost_and_source_for_tiny_bucket():
    md = usage.to_markdown(usage.session_usage(_tiny_session(), PRICES))
    row = next(line for line in md.splitlines() if line.startswith('| gpt-nano |'))
    cells = [c.strip() for c in row.strip('|').split('|')]
    cost, source = cells[6], cells[7]
    assert cost != '-'
    assert source == 'inferred'


def test_tiny_priced_model_ranks_above_free_one_across_sessions():
    priced = {'id': 's1', 'events': _tiny_session()}
    other = {'id': 's2', 'events': _call(1, 'b', 'other-model', {'usage': {'input_tokens': 3, 'output_tokens': 0}})}
    report = usage.sessions_usage([other, priced], PRICES)
    assert list(report['by_model']) == ['gpt-nano', 'other-model']
    assert [s['cost_usd'] for s in report['sessions']] == [0.0, pytest.approx(3e-7)]


def test_float_noise_is_still_rounded_away():
    events = (_call(1, 'a', 'm', {'cost_usd': 0.1}) + _call(3, 'b', 'm', {'cost_usd': 0.2}))
    bucket = usage.session_usage(events, [])['by_model']['m']
    assert bucket['reported_cost_usd'] == 0.3
    assert bucket['cost_usd'] == 0.3

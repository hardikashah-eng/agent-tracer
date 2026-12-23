"""Usage reports keep small costs visible instead of printing them as $0.0000."""
import re

from backend import usage


def llm_call(model, input_tokens, output_tokens):
    payload = {'model': model}
    after = dict(payload, usage={'input_tokens': input_tokens, 'output_tokens': output_tokens})
    return [{'seq': 1, 'ts': 1.0, 'kind': 'llm.before', 'name': model, 'call_id': 'c1', 'payload': payload},
            {'seq': 2, 'ts': 2.0, 'kind': 'llm.after', 'name': model, 'call_id': 'c1', 'payload': after}]


def test_cheap_model_call_cost_is_not_shown_as_zero():
    prices = usage.load_prices([{'match': 'mini-model', 'input': 0.15, 'output': 0.6}])
    report = usage.session_usage(llm_call('mini-model', 200, 10), prices)
    assert report['totals']['cost_usd'] == 0.000036
    md = usage.to_markdown(report)
    assert re.search(r'\$0\.0000(?!\d)', md) is None, md
    assert 'cost $0.000036 (reported -, inferred $0.000036)' in md
    assert '| mini-model | 1 | 0 | 200 | 10 | 0 | $0.000036 | inferred |' in md


def test_money_format_ranges():
    assert usage._money(0) == '-'
    assert usage._money(0.0) == '-'
    assert usage._money(1234.56789) == '$1,234.5679'
    assert usage._money(0.0001) == '$0.0001'
    assert usage._money(0.00005) == '$0.000050'
    assert usage._money(0.000001) == '$0.000001'
    assert usage._money(0.0000004) == '<$0.000001'
    assert usage._money(-0.00002) == '$-0.000020'

"""Cache-write tokens are priced at their own rate (no FastAPI imports, so this runs anywhere)."""
import pytest

from backend import usage
from backend.importers.claude_code import normalize_usage

# Placeholder prices (USD per million tokens), shaped like a provider whose 5-minute cache
# writes cost 1.25x base input and cache reads 0.1x.
PRICES = usage.load_prices({'models': [
    {'match': '^writes', 'input': 3.0, 'output': 15.0, 'cached_input': 0.3, 'cache_write_input': 3.75,
     'tiers': [{'min_input_tokens': 200000, 'input': 6.0, 'cache_write_input': 7.5}]},
    {'match': '^plain', 'input': 3.0, 'output': 15.0, 'cached_input': 0.3},
]})

# Raw Anthropic usage: input_tokens excludes cache reads and writes; the importer makes it inclusive.
RAW = {'input_tokens': 4000, 'cache_read_input_tokens': 2000, 'cache_creation_input_tokens': 4000,
       'output_tokens': 100}


def test_call_usage_reads_cache_creation_tokens():
    u = usage.call_usage({'usage': normalize_usage(RAW)})
    assert u['input'] == 10000 and u['cached'] == 2000 and u['cache_write'] == 4000


def test_cache_writes_charged_at_cache_write_rate():
    u = usage.call_usage({'usage': normalize_usage(RAW)})
    # 4000 fresh x 3 + 2000 read x 0.3 + 4000 written x 3.75 + 100 out x 15
    assert usage.infer_cost(u, usage.match_price('writes-1', PRICES)) == pytest.approx(0.0291)


def test_session_usage_prices_claude_code_cache_writes():
    events = [
        {'seq': 1, 'ts': 1.0, 'kind': 'llm.before', 'name': 'writes-1', 'call_id': 'a', 'payload': {}},
        {'seq': 2, 'ts': 2.0, 'kind': 'llm.after', 'name': 'writes-1', 'call_id': 'a',
         'payload': {'usage': normalize_usage(RAW)}},
    ]
    report = usage.session_usage(events, PRICES)
    assert report['totals']['inferred_cost_usd'] == pytest.approx(0.0291)


def test_missing_cache_write_price_falls_back_to_input_rate():
    u = usage.call_usage({'usage': normalize_usage(RAW)})
    # 8000 non-cached-read input x 3 + 2000 read x 0.3 + 100 out x 15 (the old behaviour)
    assert usage.infer_cost(u, usage.match_price('plain-1', PRICES)) == pytest.approx(0.0261)


def test_tier_overrides_cache_write_rate():
    u = usage.call_usage({'usage': {'input_tokens': 300000, 'cache_creation_input_tokens': 100000,
                                    'output_tokens': 0}})
    # tier: 200000 fresh x 6 + 100000 written x 7.5
    assert usage.infer_cost(u, usage.match_price('writes-1', PRICES)) == pytest.approx(1.95)


def test_cache_writes_never_exceed_input():
    u = usage.call_usage({'usage': {'input_tokens': 100, 'cache_read_input_tokens': 80,
                                    'cache_creation_input_tokens': 500, 'output_tokens': 0}})
    # 80 read x 0.3 + the remaining 20 as writes x 3.75; nothing negative, nothing invented
    assert usage.infer_cost(u, usage.match_price('writes-1', PRICES)) == pytest.approx(0.000099)


def test_invalid_cache_write_price_rejected():
    with pytest.raises(ValueError, match='cache_write_input'):
        usage.load_prices([{'match': 'x', 'input': 1, 'output': 1, 'cache_write_input': -1}])
    with pytest.raises(ValueError, match='cache_write_input'):
        usage.load_prices([{'match': 'x', 'input': 1, 'output': 1,
                            'tiers': [{'min_input_tokens': 1, 'cache_write_input': 'free'}]}])

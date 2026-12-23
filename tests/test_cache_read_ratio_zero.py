"""cache_read_ratio must be 0.0 (not None/'n/a') when input usage is reported but nothing was cached.

None stays reserved for "the provider never reported cache use" or "no input usage was reported".
No FastAPI imports, so this runs without the web stack installed.
"""
from backend.advisor import analyze_sessions
from backend.advisor.report import to_markdown


def _session(sid, usages):
    events, seq = [], 0
    for i, usage in enumerate(usages):
        cid = f'l{i}'
        seq += 1
        events.append({'seq': seq, 'ts': 1000.0 + i, 'kind': 'llm.before', 'name': 'model', 'call_id': cid, 'payload': {}})
        seq += 1
        events.append({'seq': seq, 'ts': 1000.5 + i, 'kind': 'llm.after', 'name': 'model', 'call_id': cid,
                       'payload': {'output': 'ok', 'usage': usage}})
    return {'id': sid, 'events': events}


def _ratios(sessions):
    report = analyze_sessions(sessions)
    return report, [d['token_budget']['cache_read_ratio'] for d in report['sessions']], report['summary']['cache_read_ratio']


def test_zero_cached_with_reported_input_is_zero_not_none():
    _, per_session, summary = _ratios([_session('s1', [{'input_tokens': 1000, 'output_tokens': 5,
                                                         'cache_read_input_tokens': 0}])])
    assert per_session == [0.0]
    assert summary == 0.0


def test_openai_style_zero_cached_tokens_detail_is_zero():
    usage = {'prompt_tokens': 800, 'completion_tokens': 5, 'prompt_tokens_details': {'cached_tokens': 0}}
    _, per_session, summary = _ratios([_session('s1', [usage, usage])])
    assert per_session == [0.0]
    assert summary == 0.0


def test_markdown_report_shows_zero_ratio_not_na():
    report, _, _ = _ratios([_session('s1', [{'input_tokens': 1000, 'cache_read_input_tokens': 0}])])
    text = to_markdown(report)
    assert 'cache-read ratio **0.0**' in text
    assert 'cache-read ratio **n/a**' not in text


def test_cache_not_reported_stays_none():
    _, per_session, summary = _ratios([_session('s1', [{'input_tokens': 1000, 'output_tokens': 5}])])
    assert per_session == [None]
    assert summary is None


def test_no_input_reported_stays_none():
    _, per_session, summary = _ratios([_session('s1', [{'output_tokens': 5, 'cache_read_input_tokens': 0}])])
    assert per_session == [None]
    assert summary is None


def test_summary_zero_when_one_session_reports_cache_and_other_does_not():
    sessions = [_session('a', [{'input_tokens': 500, 'cache_read_input_tokens': 0}]),
                _session('b', [{'input_tokens': 500}])]
    _, per_session, summary = _ratios(sessions)
    assert per_session == [0.0, None]
    assert summary == 0.0


def test_nonzero_cache_ratio_unchanged():
    sessions = [_session('a', [{'input_tokens': 900, 'cache_read_input_tokens': 300}]),
                _session('b', [{'input_tokens': 100}])]
    _, per_session, summary = _ratios(sessions)
    assert per_session == [0.333, None]
    assert summary == 0.3


def test_summary_keeps_cached_tokens_from_session_without_input():
    # Old behaviour kept: cached tokens from a session that reported no input still count toward the run ratio.
    sessions = [_session('a', [{'output_tokens': 5, 'cache_read_input_tokens': 200}]),
                _session('b', [{'input_tokens': 1000}])]
    _, per_session, summary = _ratios(sessions)
    assert per_session == [None, None]
    assert summary == 0.2

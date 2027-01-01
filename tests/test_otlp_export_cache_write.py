"""OTLP export keeps prompt-cache write tokens (no FastAPI needed)."""
from backend.importers.claude_code import normalize_usage
from backend.otlp import parse_otlp
from backend.otlp_export import session_to_otlp

CACHE_WRITE = 'gen_ai.usage.cache_creation.input_tokens'


def _session(usage):
    events = [
        {'seq': 1, 'ts': 1_700_000_000.0, 'kind': 'agent.start', 'name': 'agent', 'payload': {}},
        {'seq': 2, 'ts': 1_700_000_001.0, 'kind': 'llm.before', 'name': 'claude-x', 'call_id': 'm1',
         'payload': {'model': 'claude-x'}},
        {'seq': 3, 'ts': 1_700_000_002.0, 'kind': 'llm.after', 'name': 'claude-x', 'call_id': 'm1',
         'payload': {'model': 'claude-x', 'usage': usage}},
        {'seq': 4, 'ts': 1_700_000_003.0, 'kind': 'agent.completed', 'name': 'agent', 'payload': {}},
    ]
    return {'id': 'cache-write-session', 'status': 'completed', 'events': events}


def _chat_attrs(document):
    spans = document['resourceSpans'][0]['scopeSpans'][0]['spans']
    chat = next(s for s in spans if s['name'].startswith('chat '))
    return {a['key']: a['value'] for a in chat['attributes']}


def test_cache_creation_tokens_become_a_span_attribute():
    usage = normalize_usage({'input_tokens': 12, 'cache_read_input_tokens': 3000,
                             'cache_creation_input_tokens': 900, 'output_tokens': 40})
    attrs = _chat_attrs(session_to_otlp(_session(usage)))
    assert attrs[CACHE_WRITE] == {'intValue': '900'}
    assert attrs['gen_ai.usage.cache_read.input_tokens'] == {'intValue': '3000'}
    assert attrs['gen_ai.usage.input_tokens'] == {'intValue': '3912'}


def test_cache_write_survives_export_and_import():
    usage = normalize_usage({'input_tokens': 12, 'cache_read_input_tokens': 3000,
                             'cache_creation_input_tokens': 900, 'output_tokens': 40})
    timelines = parse_otlp(session_to_otlp(_session(usage)))
    after = next(e for tl in timelines for e in tl if e['kind'] == 'llm.after')
    assert after['payload']['usage']['cache_creation_input_tokens'] == 900
    assert after['payload']['usage']['cache_read_input_tokens'] == 3000


def test_zero_cache_write_is_exported_and_missing_is_left_out():
    zero = _chat_attrs(session_to_otlp(_session({'input_tokens': 10, 'output_tokens': 2,
                                                 'cache_creation_input_tokens': 0})))
    assert zero[CACHE_WRITE] == {'intValue': '0'}
    missing = _chat_attrs(session_to_otlp(_session({'input_tokens': 10, 'output_tokens': 2})))
    assert CACHE_WRITE not in missing


def test_bad_cache_write_values_are_dropped():
    for bad in (-5, True, float('nan'), '900', None):
        attrs = _chat_attrs(session_to_otlp(_session({'input_tokens': 10, 'output_tokens': 2,
                                                      'cache_creation_input_tokens': bad})))
        assert CACHE_WRITE not in attrs, bad
